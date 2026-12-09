#!/bin/bash
# 清理残留的 Ping_Key 沙箱容器
# 使用场景：SIGKILL 强杀进程后容器可能残留，运行此脚本清理

# 支持通过参数指定镜像名，默认为 argus_runtime:0.2.0
IMAGE_NAME="${1:-argus_runtime:0.2.0}"

echo "Searching for containers using image: $IMAGE_NAME"

# Get the list of container IDs
CONTAINER_IDS=$(docker ps -a -q --filter "ancestor=$IMAGE_NAME")

if [ -z "$CONTAINER_IDS" ]; then
    echo "No containers found using image $IMAGE_NAME; skipping."
else
    echo "Found containers: $CONTAINER_IDS"
    echo "Removing..."
    docker rm -f $CONTAINER_IDS
    echo "Cleanup completed."
fi

# 显示当前运行的容器（用于确认）
echo ""
echo "Current running containers:"
docker ps --format "table {{.ID}}\t{{.Image}}\t{{.Status}}\t{{.Names}}"