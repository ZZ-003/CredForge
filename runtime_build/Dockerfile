# 基于稳定的Ubuntu 22.04基础镜像
FROM ubuntu:22.04

# 关闭交互提示
ENV DEBIAN_FRONTEND=noninteractive

# 安装核心依赖
# 增加 locales 和 iputils-ping 是开发环境常用建议，防止中文乱码和网络调试问题
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    openssh-server git python3 python3-pip python-is-python3 \
    bash locales vim procps tar curl wget iputils-ping \
    # 数据库验活常用的系统客户端工具
    mysql-client postgresql-client redis-tools \
    # 编译某些 Py 包所需的依赖 (如 cryptography, psycopg2)
    build-essential libssl-dev libffi-dev libpq-dev \
    nmap \
    && update-ca-certificates \
    && locale-gen en_US.UTF-8 \
    && pip install --no-cache-dir --upgrade pip certifi
    # && rm -rf /var/lib/apt/lists/*

# 设置语言环境（可选，防止终端乱码）
ENV LANG=en_US.UTF-8

# SSH配置
RUN mkdir -p /var/run/sshd \
    && sed -i 's/#PermitRootLogin prohibit-password/PermitRootLogin yes/' /etc/ssh/sshd_config \
    && sed -i 's/#UseDNS yes/UseDNS no/' /etc/ssh/sshd_config \
    # 修改 root 密码
    && echo 'root:123' | chpasswd

# 3. Python 环境配置与全量验活包安装
RUN pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple \
    && python3 -m pip install --upgrade pip
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt



# 工作目录
RUN mkdir -p /home/workspace
WORKDIR /home/workspace

# 准备自定义执行器
COPY executor.py .
RUN chmod +x executor.py

EXPOSE 22

# --- 核心修改 ---
# -D: 守护进程前台运行 (必须)
# -e: 将日志输出到标准错误 (方便 docker logs 查看日志)
CMD ["/usr/sbin/sshd", "-D", "-e"]