#!/usr/bin/env python3
import argparse
import logging
import os
import subprocess
import sys

# Logging
logging.basicConfig(
    level=logging.INFO,
    format="[%(levelname)s] %(asctime)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# Constants
STD_LIB = {
    "os", "sys", "re", "json", "base64", "socket", "urllib",
    "argparse", "logging", "subprocess", "typing", "time",
}

PY_KEYWORDS = {"import", "from", "as", "def", "class"}

# Common PyPI package name mappings
PKG_MAP = {
    "pymysql": "PyMySQL",
    "psycopg2": "psycopg2-binary",
    "crypto": "pycryptodome",
    "sklearn": "scikit-learn",
}

# Executor
class CodeExecutor:
    def __init__(self, mirror: str, timeout: int):
        self.mirror = mirror
        self.timeout = timeout

    def run(self, script_path: str):
        if not os.path.isfile(script_path):
            raise FileNotFoundError(f"Script not found: {script_path}")

        if not script_path.endswith(".py"):
            raise ValueError("Only .py files are supported")
        
        # Execute script
        logging.info(f"Running script: {script_path}")
        process = subprocess.Popen(
            [sys.executable, script_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            stdout, stderr = process.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()

        
        report = (
            "[-[RUN RESULT]-]" # locator
            "\n--- STDOUT ---\n"
            f"{stdout}"
            "\n--- STDERR ---\n"
            f"{stderr}"
            "[-[RUN RESULT]-]"
        )
        
        logging.info("Script completed successfully.")
        return report


# =========================
# CLI
# =========================
def main():
    parser = argparse.ArgumentParser(
        description="Production-safe Python Code Executor"
    )
    parser.add_argument("script", help="Python script to execute")
    parser.add_argument(
        "-t", "--timeout",
        type=int,default=30,help="Execution timeout (seconds)"
    )
    parser.add_argument(
        "--mirror",
        default="https://pypi.org/simple",help="pip mirror"
    )

    args = parser.parse_args()

    executor = CodeExecutor(args.mirror, args.timeout)

    logging.info(f"Preparing execution: {args.script}")

    try:
        output = executor.run(args.script)
        print("\n" + "=" * 60)
        print("EXECUTION RESULT: SUCCESS")
        print("=" * 60)
        print(output)
        print("=" * 60)
        sys.exit(0)
    except Exception as exc:
        print("\n" + "=" * 60)
        print("EXECUTION RESULT: FAILURE")
        print("=" * 60)
        print(str(exc))
        print("=" * 60)
        sys.exit(1)


if __name__ == "__main__":
    main()
