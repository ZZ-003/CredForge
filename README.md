## 环境快速搭建

在项目根目录下执行

```bash
uv sync
```

即可同步环境

## 构建 runtime

在 `runtime_build` 目录下执行

```bash
docker build -t argus_runtime:0.2.0 .
```

即可创建 runtime sandbox

## 使用

运行 main.py 即可启用 demo

## Web 展示台

项目新增了一个轻量前后端展示站，包含登录登出、文件上传、审计任务、日志查看和验证模板管理。

默认登录账号：

```text
admin / admin123
```

生产或公开网络环境请通过环境变量覆盖默认值：

```bash
export CREDPROBE_WEB_USER=admin
export CREDPROBE_WEB_PASSWORD='change-me'
export CREDPROBE_WEB_SECRET='replace-with-a-random-secret'
```

启动方式：

```bash
uv run python -m uvicorn src.web.app:app --host 0.0.0.0 --port 8000
```

访问 `http://127.0.0.1:8000`。上传文件后，后端会调用现有 `AppEngine` 工作流，并把任务数据保存到 `web_data/`。

### Windows EXE 打包

Web 平台可以打包成一个 Windows 本地启动器。双击 `CredForge.exe` 后会启动本地
FastAPI 服务并自动打开浏览器。

在 Windows PowerShell 中执行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\build_windows_exe.ps1
```

构建产物位于：

```text
dist\CredForge\
```

交付时请分发整个 `dist\CredForge` 目录；`CredForge.exe` 依赖同级目录内的运行文件。

运行目录说明：

- `config\`：模型、代理、沙箱等配置；可在 exe 同级目录修改。
- `.env`：模型 API key 和 Web 登录配置；可从 `.env.example` 复制。
- `web_data\`：上传文件、审计任务、数据集和报告。
- `memory\`：验证模板库。

能力边界：

- Demo 审计可用于快速展示平台闭环。
- Live 审计仍依赖 Docker Desktop、`argus_runtime:0.2.0` 镜像、网络和模型 API key。
- EXE 不内置 Docker，也不内置模型服务。

## VS Code 扩展

项目提供了一个名为 CredForge 的轻量 VS Code 客户端，目录为
`vscode-extension/`。扩展复用本地 CredForge 后端的完整工作流：

```text
Extractor → Generator/模板命中 → Docker Runner → Fixer → Learner
```

安装已构建的 VSIX：

```bash
code --install-extension vscode-extension/credforge-0.1.0.vsix
```

使用前先启动 Web 后端，然后从命令面板执行：

- `CredForge: Scan Workspace for Exposed Credentials`
- `CredForge: Scan Current File`
- `CredForge: Show Last Audit Report`
- `CredForge: Configure Backend Credentials`

扩展会在通知区域显示实时审计阶段，在 Webview 中展示完整凭据执行管线，并在
VS Code Problems 面板中标记命中的本地文件位置。凭据值默认遮盖。
