import base64
import io
import json
import logging
import re
import shlex
import tarfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import docker

from src.config.settings import settings
from src.core.models import RunnerRecord


class NodeRunner:
    def __init__(self, image=None, code_timeout=None):
        self.node_name = "Runner"
        self.logger = logging.getLogger(self.node_name)
        self.logger.info(f"initialize {self.node_name}...")
        self.image = image or settings.BASE_IMAGE

        # ── 从配置文件加载容器代理与 SSL 设置 ──
        self.proxy_env = {}
        # pip 镜像源：通过 PIP_INDEX_URL 环境变量注入容器，运行时生效。https://pypi.tuna.tsinghua.edu.cn/simple
        pip_mirror = settings.CONTAINER_PIP_MIRROR
        if pip_mirror:
            self.proxy_env["PIP_INDEX_URL"] = pip_mirror
            self.proxy_env["PIP_TRUSTED_HOST"] = pip_mirror.split("//")[-1].split("/")[0]
            self.logger.info(f"Container pip mirror: {pip_mirror}")

        if settings.CONTAINER_PROXY_ENABLED:
            proxy_host = settings.CONTAINER_PROXY_HOST
            proxy_port = settings.CONTAINER_PROXY_PORT
            proxy_url = f"http://{proxy_host}:{proxy_port}"
            no_proxy = settings.CONTAINER_NO_PROXY

            self.proxy_env.update({
                "http_proxy": proxy_url,
                "https_proxy": proxy_url,
                "ftp_proxy": proxy_url,
                "all_proxy": f"socks5h://{proxy_host}:{proxy_port}",
                "HTTP_PROXY": proxy_url,
                "HTTPS_PROXY": proxy_url,
                "ALL_PROXY": f"socks5h://{proxy_host}:{proxy_port}",
                "no_proxy": no_proxy,
                "NO_PROXY": no_proxy,
                "HF_ENDPOINT": settings.CONTAINER_HF_ENDPOINT,
            })
            self.logger.info(f"Container proxy enabled: {proxy_url}")

        # SSL 配置：当代理可能做 MITM 导致 SSLError 时，允许关闭验证
        if not settings.CONTAINER_SSL_VERIFY:
            self.proxy_env["PYTHONHTTPSVERIFY"] = "0"
            self.proxy_env["CURL_CA_BUNDLE"] = ""
            self.proxy_env["REQUESTS_CA_BUNDLE"] = ""
            self.proxy_env["NODE_TLS_REJECT_UNAUTHORIZED"] = "0"
            self.logger.info("Container SSL verification disabled")

        # 懒加载：不在构造时创建容器
        self.container = None
        self.client = None
        self.job_id = None
        self.code_timeout = code_timeout or settings.CONTAINER_CODE_TIMEOUT

        self.env_vars = self.proxy_env.copy()

        self.executed_commands: list[dict] = []  # 已执行的命令及其结果
        self.result_list: list[RunnerRecord] = []

    def _create_sandbox(self) -> tuple[Any, Any]:
        """
        创建 Docker 客户端并进行权限检查
        """
        container = None
        client = None
        # Web/background workers must report Docker failures to their caller.
        # Re-execing through sudo or calling sys.exit() can terminate the worker
        # without allowing the audit job to be marked as failed.
        try:
            client = docker.from_env()
            client.ping()
        except docker.errors.DockerException as e:
            error_str = str(e).lower()
            if (
                "permission denied" in error_str
                or "connect to the docker daemon" in error_str
            ):
                message = (
                    "Cannot connect to Docker. Ensure the Docker service is running "
                    "and the application user can access the Docker socket."
                )
            else:
                message = f"Docker connection error: {e}"
            self.logger.error(message)
            raise RuntimeError(message) from e
        # 创建容器
        self.logger.info(f"Initializing sandbox: {self.image}")
        try:
            run_kwargs = {
                "image": self.image,
                "entrypoint": "/bin/sh",
                "command": "-c 'tail -f /dev/null'",
                "detach": True,
                "remove": True,
                "network_mode": "bridge",
                "mem_limit": settings.CONTAINER_MEMORY_LIMIT,
                "nano_cpus": settings.CONTAINER_NANO_CPUS,
                "pids_limit": settings.CONTAINER_PIDS_LIMIT,
            }
            if self.job_id:
                run_kwargs["labels"] = {"credforge.job_id": self.job_id}
            if settings.CONTAINER_PROXY_ENABLED:
                run_kwargs["extra_hosts"] = {"host.docker.internal": "host-gateway"}
                run_kwargs["environment"] = self.proxy_env

            container = client.containers.run(**run_kwargs)

            retry = 0
            while container.status != "running":
                container.reload()
                if container.status == "exited":
                    raise RuntimeError("Container exits unexpectedly after starting")
                time.sleep(0.2)
                retry += 1
                if retry > 25:  # About 5 seconds timeout
                    raise TimeoutError("Docker container startup timeout")

            # 运行时注入 executor.py，使任何基础镜像都能工作
            self._inject_executor(container)
        except Exception as e:
            self.logger.error(f"Error during startup phase: {e}")
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:
                    self.logger.exception("Failed to clean up startup container")
            raise e
        return container, client

    def _inject_executor(self, container) -> None:
        """将本地 runtime_build/executor.py 注入容器 /home/workspace/，使任何基础镜像都可用"""
        executor_src = settings.BASE_PATH / "runtime_build" / "executor.py"
        if not executor_src.exists():
            self.logger.warning(f"executor.py not found at {executor_src}, skipping injection")
            return

        # 确保目标目录存在
        container.exec_run("mkdir -p /home/workspace")

        # 构造 tar 包并通过 put_archive 传入容器
        file_data = executor_src.read_bytes()
        buf = io.BytesIO() # put_archive 只需要一个 可读的流对象 ，用内存缓冲区可以省去磁盘往返和清理临时文件的麻烦
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo(name="executor.py")
            info.size = len(file_data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(file_data))
        buf.seek(0)
        container.put_archive("/home/workspace", buf)
        self.logger.info("Injected executor.py into container /home/workspace/")

    def add_env_vars(self, env_vars: dict[str, str]):
        """
        添加环境变量配置
        """
        self.env_vars.update(env_vars)

    def _cleanup(self):
        """
        无论何种情况，确保容器被销毁
        """
        if self.container:
            try:
                self.logger.info(
                    f"Destroy the sandbox container ({self.container.short_id})..."
                )
                self.container.remove(force=True)
            except docker.errors.NotFound:
                pass
            except Exception:
                pass
            finally:
                self.container = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """
        上下文管理器退出时自动清理
        """
        self._cleanup()

    def __del__(self):
        """
        对象被垃圾回收时的最后兜底清理。
        解释器关闭阶段模块可能已被置 None，此时跳过清理。
        """
        try:
            if self.container and docker is not None:
                self._cleanup()
        except Exception:
            pass

    def _make_runner_record(
        self,
        script_content: str = "",
        success: bool = False,
        output: str | None = None,
        error_msg: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        script_execution_time: float | None = None,
        executed_commands: list | None = None,
        commands_execution_time: float | None = None,
        append: bool = True,
    ) -> RunnerRecord:
        """Create a RunnerRecord consistently and optionally append to `result_list`."""
        rec = RunnerRecord(
            agent_name=self.node_name,
            script_content=script_content,
            code_run_success=success,
            executed_commands=executed_commands or list(self.executed_commands),
            output=output,
            error_msg=error_msg,
            container_id=self.container.short_id if self.container else None,
        )

        # timestamps
        try:
            rec.start_time = start_time or datetime.now().isoformat()
        except Exception:
            pass
        try:
            rec.end_time = end_time or ""
        except Exception:
            pass
        try:
            rec.script_execution_time = script_execution_time or 0.0
        except Exception:
            pass
        # command execution timing
        try:
            rec.commands_execution_time = commands_execution_time or 0.0
        except Exception:
            pass

        # 根据 code_run_success 和 error_msg 设置 status
        rec.status = "success" if success and error_msg is None else "failed"

        if append:
            self.result_list.append(rec)

        return rec

    # endregion

    def _filter_output(self, raw_output: str) -> dict:
        """
        从原始输出中提取有效信息，判断脚本执行结果。
        """
        marker = r"\[-\[RUN RESULT\]-\]"
        # 1. 提取核心内容块
        pattern = f"{marker}(.*?){marker}"
        match = re.search(pattern, raw_output, re.DOTALL)

        if not match:
            return {
                "code_run_success": False,
                "output": "Error: Output markers not found",
            }

        match_str = match.group(1).strip()

        # 2. 分离 stdout 和 stderr
        parts = re.split(r"--- STDERR ---", match_str)
        stdout = parts[0].replace("--- STDOUT ---", "").strip()
        stderr = parts[1].strip() if len(parts) > 1 else ""

        # 3. 优化后的判定逻辑：
        #    核心原则：如果 stdout 中已经包含合法的状态行 [VALID]/[INVALID]/[WARNING]，
        #    则认为脚本业务逻辑正常完成，即使 stderr 中有一些警告/日志信息也视为成功。
        #    只有 stdout 中没有合法状态行时，才依赖 stderr 中的错误关键词来判断失败。
        is_framework_success = "EXECUTION RESULT: SUCCESS" in raw_output
        
        # 检查 stdout 是否包含合法的结构化状态输出
        has_valid_status = bool(
            re.search(r"^\[(VALID|INVALID|WARNING)\]:", stdout, re.MULTILINE)
        )
        
        if has_valid_status:
            # stdout 中有合法状态行 → 业务逻辑正常完成，视为成功
            is_success = True
        elif is_framework_success:
            # 框架报告成功，但 stdout 无合法状态行 → 检查 stderr 中是否有致命错误
            # 仅检查真正的 Python 致命错误关键词，避免误判
            fatal_patterns = ["SyntaxError", "Traceback (most recent call last)"]
            is_success = not any(kw in stderr for kw in fatal_patterns)
        else:
            is_success = False

        return {
            "code_run_success": is_success,
            "output": stdout if is_success else (stderr or stdout),
        }

    def execute_command(self, command: str) -> dict:
        """
        在容器内执行单条命令并返回执行结果
        
        Args:
            command: 要执行的命令字符串
            
        Returns:
            dict: 包含 command, success, output, error, duration 的执行结果
        """
        if not command or not command.strip():
            return {
                "command": command,
                "success": False,
                "output": "",
                "error": "Empty command",
                "duration": 0.0,
            }

        self.logger.info(f"Executing command: {command}")
        start_time = time.monotonic()

        try:
            # 使用 sh -c 运行以确保环境变量和路径正确
            exec_res = self.container.exec_run(cmd=f"sh -c '{command}'")
            duration = round(time.monotonic() - start_time, 4)

            output = exec_res.output.decode("utf-8", errors="ignore")
            success = exec_res.exit_code == 0

            result = {
                "command": command,
                "success": success,
                "output": output,
                "error": None if success else f"Exit code: {exec_res.exit_code}",
                "duration": duration,
            }

            if success:
                self.logger.info(f"Command succeeded: {command[:50]}...")
            else:
                self.logger.error(f"Command failed: {command[:50]}..., error: {output[:200].replace(chr(10), ' ').strip()}")

            return result

        except Exception as e:
            duration = round(time.monotonic() - start_time, 4)
            self.logger.error(f"Exception during command execution: {str(e)}")
            return {
                "command": command,
                "success": False,
                "output": "",
                "error": f"Exception: {str(e)}",
                "duration": duration,
            }

    def execute_commands(self, commands: list[str]) -> tuple[bool, list[dict], float]:
        """
        在容器内按顺序执行命令列表，每条命令都记录执行结果
        自动跳过已在本轮测试中成功执行过的相同命令（去重）
        
        Args:
            commands: 要执行的命令列表
            
        Returns:
            tuple: (所有命令是否成功, 命令执行结果列表, 总执行时间)
        """
        if not commands:
            return True, [], 0.0

        # 收集已成功执行的命令（用于去重）
        already_succeeded = {
            rec["command"] for rec in self.executed_commands 
            if rec.get("success", False)
        }

        results = []
        total_time = 0.0
        all_success = True

        for cmd in commands:
            # 跳过已成功执行的相同命令
            if cmd in already_succeeded:
                self.logger.info(f"Skipping already succeeded command: {cmd}")
                continue
                
            result = self.execute_command(cmd)
            results.append(result)
            total_time += result.get("duration", 0.0)

            # 记录到实例的 executed_commands 列表
            self.executed_commands.append(result)

            if not result.get("success", False):
                all_success = False
                self.logger.error(f"Command failed, stopping execution: {cmd}")
                break  # 命令失败时停止执行后续命令
            else:
                # 成功执行后加入已成功集合（避免后续重复）
                already_succeeded.add(cmd)

        return all_success, results, round(total_time, 4)

    def execute(self, code_str: str) -> RunnerRecord:
        # 设置环境变量，执行代码，返回结果
        self.logger.info("Executing script in sandbox...")
        if not code_str or not code_str.strip():
            raise ValueError("代码内容不能为空")
        start_monotonic = time.monotonic()
        cur_result = RunnerRecord(
            agent_name=self.node_name,
            script_content=code_str,
            code_run_success=False,
            executed_commands=list(self.executed_commands),
            container_id=self.container.short_id if self.container else None,
        )
        # record ISO timestamp
        try:
            cur_result.start_time = datetime.now().isoformat()
        except Exception:
            pass
        try:
            # str -> bytes -> base64 bytes -> str
            code_base64_str = base64.b64encode(code_str.encode("utf-8")).decode("utf-8")
            interpreter = r"python3 /home/workspace/executor.py"
            # 4. 生成唯一临时文件名
            tmp_file = f"/tmp/task_{uuid.uuid4().hex}.py"

            env_dict = self.env_vars.copy()  # 调用者编码
            env_dict.setdefault("PYTHONUNBUFFERED", "1")
            cur_result.env_vars = env_dict.copy()

            env_cmds = [
                f"export {k}={shlex.quote(str(v))}" for k, v in env_dict.items()
            ]
            env_prefix = " && ".join(env_cmds) + " && " if env_cmds else ""

            full_cmd = (
                f"sh -c '{env_prefix} "
                f"echo {code_base64_str} | base64 -d > {tmp_file} && "
                f"timeout {self.code_timeout} {interpreter} {tmp_file}; "
                f"EXIT_CODE=$?; exit $EXIT_CODE'"
                # f"EXIT_CODE=$?; rm -f {tmp_file}; exit $EXIT_CODE'"
            )

            self.logger.info(f"Executing Python code in sandbox: {code_str[:50].replace(chr(10), ' ').strip()}...")
            exec_res = self.container.exec_run(cmd=full_cmd)
            wrap_raw_output = exec_res.output.decode("utf-8", errors="ignore").strip()
            raw_output = self._filter_output(wrap_raw_output)

            exit_code = exec_res.exit_code
            success = exit_code == 0

            # 记录结果
            cur_result.output = raw_output["output"]
            cur_result.code_run_success = raw_output["code_run_success"]
            cur_result.script_execution_time = round(
                time.monotonic() - start_monotonic, 4
            )

            # 7. 错误信息处理
            error_msg = None
            if exit_code == 124:
                # 超时直接判定为 INVALID，不再进入 Fixer 重试
                cur_result.output = f"[INVALID]: Task timed out after {self.code_timeout}s (execution exceeded time limit)"
                cur_result.code_run_success = True
                error_msg = None
                success = True
            elif not success:
                # 如果是 Python，错误通常在 raw_output (stderr) 里，这里记录退出码
                error_msg = f"Runtime Error (Exit Code: {exit_code})"
            elif not cur_result.code_run_success:
                # exit_code==0 但 _filter_output 检测到脚本执行失败（如 stderr 中有 Traceback）
                error_msg = "Code execution failed (errors detected in output)"
            cur_result.error_msg = error_msg

        except Exception as e:
            self.logger.error(f"Task execution exception: {str(e)}")
            cur_result.code_run_success = False
            cur_result.script_execution_time = round(
                time.monotonic() - start_monotonic, 4
            )
            cur_result.error_msg = f"Internal Executor Error: {str(e)}"
        # finalize end_time
        try:
            cur_result.end_time = datetime.now().isoformat()
        except Exception:
            pass
        # cur_result.status
        cur_result.status = "success" if cur_result.error_msg is None else "failed"

        self.logger.info(
            f"Task execution completed: success={cur_result.code_run_success}, elapsed_time={cur_result.script_execution_time}s"
        )
        self.result_list.append(cur_result)
        return cur_result

    def process(self, state: dict) -> dict:
        """
        Process the graph state: execute env commands, set env vars, execute code.
        Returns a dict containing execution outcome and a serialized runner record.
        
        注意：每次新的测试用例开始时（retry_count == 0），会创建新的沙箱容器，确保测试用例之间隔离。
        同一测试用例内的 fixer 循环会复用同一个容器。
        """
        self.logger.info("Runner process start...")
        
        # 如果是新测试用例（retry_count == 0），销毁旧容器并创建新容器
        # 确保测试用例之间隔离，同时 fixer 循环内复用同一容器
        retry_count = state.get("retry_count", 0)
        if retry_count == 0:
            # 新测试用例：清空历史命令记录，创建新容器
            self.executed_commands = []
            self._cleanup()
            self.container, self.client = self._create_sandbox()
            self.logger.info(f"New test case: created fresh sandbox container: {self.container.short_id}")
        else:
            self.logger.info(f"Fixer retry {retry_count}: reusing existing container: {self.container.short_id if self.container else 'None'}")
            # 确保容器存在（防止异常情况）
            if not self.container:
                self.container, self.client = self._create_sandbox()
                self.logger.info(f"Container was missing, created new one: {self.container.short_id}")

        start_ts = time.monotonic()
        start_time = datetime.now().isoformat()

        # gen_code = state.get("gen_code", "")
        # env_config = state.get("env_config") or {}

        code_env_list = state.get("code_env_list") or []
        if not code_env_list:
            self.logger.error("code_env_list is empty — Generator likely failed. Skipping execution.")
            fail_rec = self._make_runner_record(
                script_content="",
                success=False,
                output=None,
                error_msg="No code generated (code_env_list is empty)",
                start_time=start_time,
                script_execution_time=0.0,
            )
            return {
                "final_verification_result": fail_rec.output,
                "runner_outputs": [fail_rec.output],
                "runner_records": [fail_rec.model_dump()],
            }

        # code_env_list = [
        #     {"code": "...v1 原始版...", "commands": ["pip install redis"], "base_image": "argus_runtime:0.2.0"},
        #     {"code": "...v2 修复版...", "commands": ["pip install redis", "apt-get install -y redis-tools"], "base_image": "argus_runtime:0.2.0"},
        # ]
        code_env = code_env_list[-1]
        to_run_code = code_env["code"]

        # 支持可选的 env_vars 从 state 传入
        state_envs = state.get("env_vars") or {}
        if isinstance(state_envs, dict) and state_envs:
            self.add_env_vars(state_envs)

        # 解析 commands
        commands = []
        try:
            # ["pip install requests, apt-get install -y libpq-dev ..."] 等环境配置指令
            if isinstance(code_env, dict):
                commands = code_env.get("commands", []) or []
        except Exception:
            self.logger.warning(
                "Invalid env_config format; skipping command execution."
            )

        # 执行环境配置命令
        commands_execution_time = 0.0
        if commands:
            ok, cmd_results, commands_execution_time = self.execute_commands(commands)
            if not ok:
                # 获取失败的命令信息
                failed_cmd = next((r for r in cmd_results if not r.get("success")), None)
                failed_cmd_name = failed_cmd.get('command', 'unknown') if failed_cmd else 'unknown'
                failed_cmd_output = failed_cmd.get("output", "") if failed_cmd else ""
                failed_cmd_error = failed_cmd.get("error", "") if failed_cmd else ""
                err_msg = f"Command execution failed: {failed_cmd_name}"
                # 组合完整的错误信息，供 fixer 参考
                err_output = f"[COMMAND FAILED] {failed_cmd_name}\n"
                if failed_cmd_error:
                    err_output += f"Error: {failed_cmd_error}\n"
                if failed_cmd_output:
                    err_output += f"Output:\n{failed_cmd_output}"
                err_output = err_output.strip()

                self.logger.error(f"Command failed: {failed_cmd_name}, error: {(failed_cmd_output[:200] if failed_cmd_output else failed_cmd_error).replace(chr(10), ' ').strip()}")

                fail_rec = self._make_runner_record(
                    script_content=to_run_code or "",
                    success=False,
                    output=err_output,
                    error_msg=err_msg,
                    start_time=start_time,
                    script_execution_time=round(time.monotonic() - start_ts, 4),
                    commands_execution_time=commands_execution_time,
                )
                return {
                    "final_verification_result": err_output,
                    "runner_outputs": [fail_rec.output],
                    "runner_records": [fail_rec.model_dump()],
                }

        # Ensure we have code to run
        if not to_run_code or not str(to_run_code).strip():
            err_msg = "No code to execute"
            self.logger.error(err_msg)
            fail_rec = self._make_runner_record(
                script_content=to_run_code or "",
                success=False,
                output=None,
                error_msg=err_msg,
                start_time=start_time,
                script_execution_time=round(time.monotonic() - start_ts, 4),
            )
            return {
                "final_verification_result": fail_rec.output,
                "runner_outputs": [fail_rec.output],
                "runner_records": [fail_rec.model_dump()],
            }

        # 执行代码 (measure script execution time inside execute())
        run_rec = self.execute(str(to_run_code))

        # attach command timing breakdown to the run record
        try:
            run_rec.commands_execution_time = commands_execution_time
        except Exception:
            pass

        # finish timing for process: set total duration on AgentResult
        end_time = datetime.now().isoformat()
        run_rec.end_time = end_time
        try:
            run_rec.duration = round(time.monotonic() - start_ts, 4)
        except Exception:
            pass

        result_wrap = {
            "final_verification_result": run_rec.output,
            "runner_outputs": [run_rec.output],
            "runner_records": [run_rec.model_dump()],
        }
        return result_wrap


# --- 使用示例 ---
if __name__ == "__main__":
    agent = NodeRunner()
    try:
        # agent.add_env_vars(my_envs)
        state = {
            "code_env_list": [
                {
                    "code": '# pip install psycopg2-binary\nimport socket\nimport psycopg2\nfrom psycopg2 import OperationalError\n\n# region key_info\nusername = "testuser"\npassword = "TestPass123!"\nhost = "219.223.206.186"\nport = 5433\n# endregion\n\n\ndef tcp_reachability_check() -> None:\n    with socket.create_connection((host, port), timeout=6):\n        return\n\n\ndef postgres_auth_check() -> str:\n    conn = psycopg2.connect(\n        host=host,\n        port=port,\n        user=username,\n        password=password,\n        dbname="postgres",\n        connect_timeout=6,\n        sslmode="prefer",\n    )\n    try:\n        with conn.cursor() as cur:\n            cur.execute("SELECT current_user;")\n            current_user = cur.fetchone()[0]\n            cur.execute("SELECT version();")\n            version = cur.fetchone()[0]\n        return f"current_user={current_user}; version={version}"\n    finally:\n        conn.close()\n\n\ndef main() -> None:\n    try:\n        tcp_reachability_check()\n    except (socket.timeout, OSError) as exc:\n        print(f"[INVALID]: cannot establish TCP connection to {host}:{port} ({exc})")\n        return\n\n    try:\n        proof = postgres_auth_check()\n        print(f"[VALID]: connected to {host}:{port}; {proof}")\n        return\n    except OperationalError as exc:\n        msg = str(exc).strip().replace("\\n", " ")\n        if "password authentication failed" in msg.lower():\n            print(\n                f"[WARNING]: service reachable at {host}:{port}; authentication rejected (password authentication failed)"\n            )\n            return\n        if "no pg_hba.conf entry" in msg.lower():\n            print(\n                f"[WARNING]: service reachable at {host}:{port}; connection rejected by pg_hba.conf rules ({msg})"\n            )\n            return\n        if "does not exist" in msg.lower() and "database" in msg.lower():\n            print(\n                f"[WARNING]: service reachable at {host}:{port}; database \'postgres\' not accessible/does not exist ({msg})"\n            )\n            return\n        print(f"[WARNING]: service reachable at {host}:{port}; authentication/handshake failed ({msg})")\n        return\n\n\nif __name__ == "__main__":\n    main()\n',
                    "commands": ["pip install --no-cache-dir psycopg2-binary"],
                    "base_image": settings.BASE_IMAGE,
                }
            ],
        }
        result = agent.process(state)

        # print(result)

        print("agent执行完毕")

        save_path = Path(
            settings.BASE_PATH / "agent_output_simple" / f"{Path(__file__).stem}.json"
        )
        save_path.parent.mkdir(exist_ok=True, parents=True)
        save_path.write_text(json.dumps(result, indent=4), encoding="utf-8")
        print(f"输出json已保存到: {save_path}")

    except Exception as e:
        print(f"Agent 执行异常: {str(e)}")

    finally:
        del agent
