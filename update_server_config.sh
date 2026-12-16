#!/usr/bin/env bash
# 一键修改服务 server_config.json 的 workers/threads，同步进容器后重启容器。
#
# 用法:
#   ./update_server_config.sh <server_config.json_path> <container_name> <service_name> <workers> <threads> \
#     [--target-path /容器内/绝对路径/server_config.json]
#
# 默认容器内目标路径：/hexapp/ai-<service_name>-serving/conf/server_config.json；
# 服务名/镜像名形如 ai-<x>-serving[-后缀]（如 ai-fs-serving-rs）时，容器内目录就是
# 它本身，即 /hexapp/ai-fs-serving-rs/conf/server_config.json。
# 服务不在这个约定路径时，用 --target-path（或环境变量 TARGET_PATH）指定；
# 目标目录不存在会自动创建。
#
# 示例:
#   ./update_server_config.sh ./server_config.json bsocr-container bsocr 2 4
#   ./update_server_config.sh ./server_config.json bsocr-container bsocr 2 4 \
#     --target-path /opt/app/conf/server_config.json

set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  ./update_server_config.sh <server_config.json_path> <container_name> <service_name> <workers> <threads> \
[--target-path CONTAINER_PATH]

Example:
  ./update_server_config.sh ./server_config.json bsocr-container bsocr 2 4
  ./update_server_config.sh ./server_config.json bsocr-container bsocr 2 4 \
    --target-path /opt/app/conf/server_config.json

This script will:
  1. Update "workers" and "threads" in the local server_config.json
  2. Copy the file into the container at:
     --target-path 给出的路径，或默认 /hexapp/ai-<service_name>-serving/conf/server_config.json
     （服务名/镜像名是 ai-<x>-serving[-后缀] 时用其自身作目录）
     （目标目录不存在会自动 mkdir -p）
  3. Restart the target Docker container

Environment:
  TARGET_PATH   same as --target-path (the flag wins)
EOF
}

if [[ $# -lt 5 ]]; then
  usage
  exit 1
fi

config_path="$1"
container_name="$2"
service_name="$3"
workers="$4"
threads="$5"
shift 5

target_path="${TARGET_PATH:-}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-path)
      if [[ $# -lt 2 ]]; then echo "❌ --target-path 缺少参数" >&2; exit 1; fi
      target_path="$2"; shift 2 ;;
    --target-path=*)
      target_path="${1#*=}"; shift ;;
    *)
      echo "❌ 未知选项: $1" >&2; exit 1 ;;
  esac
done

if [[ -z "$target_path" ]]; then
  # 通用规则（不针对任何具体服务）：ai-<x>-serving[-后缀] 这种镜像名，容器内目录
  # 就是它自己（ai-fs-serving-rs → /hexapp/ai-fs-serving-rs）；其余按
  # ai-<服务名>-serving 约定。
  tdir=${service_name##*/}
  tdir=${tdir%%@*}
  tdir=${tdir%%:*}
  # 去掉前后空白，和 python 版 strip() 保持一致
  tdir="${tdir#"${tdir%%[![:space:]]*}"}"
  tdir="${tdir%"${tdir##*[![:space:]]}"}"
  if [[ -z "$tdir" || "$tdir" == "." || "$tdir" == ".." ]]; then
    echo "❌ 服务名 '$service_name' 无法推导容器内目录；请用 --target-path 指定" >&2
    exit 1
  fi
  if [[ "$tdir" == *"*"* || "$tdir" == *"?"* || "$tdir" == *"["* ]]; then
    echo "❌ 服务名 '$service_name' 含通配符，无法推导容器内目录；请用 --target-path 指定" >&2
    exit 1
  fi
  if [[ "$tdir" =~ ^ai-.+-serving([._-].*)?$ ]]; then
    target_path="/hexapp/${tdir}/conf/server_config.json"
  elif [[ "$tdir" == ai-* || "$tdir" == *-serving* ]]; then
    echo "❌ 服务名 '$service_name' 不像 ai-<服务名>-serving，无法推导容器内目录；请用 --target-path 指定" >&2
    exit 1
  else
    # 只用最后一段（tdir），绝不把带 / 的原值拼进容器内路径
    target_path="/hexapp/ai-${tdir}-serving/conf/server_config.json"
  fi

  # 上面只是“约定”：真机目录常常就是镜像名（ai-fs-serving-rs），按约定
  # docker cp 会“成功”地把配置写进一个没人读的新目录。交给共用解析器核对容器实况。
  here=$(cd -- "$(dirname -- "$0")" && pwd)
  CCP_LIB=""
  for cand in "$here/container_config_path.sh" "$here/lib/container_config_path.sh"; do
    if [[ -f "$cand" ]]; then CCP_LIB=$cand; break; fi
  done
  if [[ -z "$CCP_LIB" ]]; then
    echo "❌ 找不到 container_config_path.sh（无法确定容器内目标路径，未改配置）" >&2
    exit 1
  fi
  # shellcheck source=container_config_path.sh
  . "$CCP_LIB"
  resolved_target=""
  if ! resolved_target=$(resolve_container_config_target "$container_name" "$tdir" "$target_path"); then
    echo "❌ 无法确定容器内 server_config.json 的位置（未改配置）" >&2
    exit 1
  fi
  target_path=$resolved_target
fi
if [[ "$target_path" != /* ]]; then
  echo "❌ 目标路径必须是容器内绝对路径: $target_path" >&2
  exit 1
fi
if [[ "$target_path" == *:* ]]; then
  echo "❌ 目标路径不能包含冒号（docker cp 语法冲突）: $target_path" >&2
  exit 1
fi

echo "参数验证通过: config_path=$config_path, container_name=$container_name, service_name=$service_name, workers=$workers, threads=$threads"
echo "容器内目标路径: $target_path"

if [[ ! -f "$config_path" ]]; then
  echo "Config file not found: $config_path" >&2
  exit 1
fi

echo "配置文件存在: $config_path"

if ! [[ "$workers" =~ ^[0-9]+$ ]]; then
  echo "workers must be a non-negative integer: $workers" >&2
  exit 1
fi

if ! [[ "$threads" =~ ^[0-9]+$ ]]; then
  echo "threads must be a non-negative integer: $threads" >&2
  exit 1
fi

echo "workers 和 threads 验证通过: workers=$workers, threads=$threads"

PY_BIN=$(command -v python3 || command -v python || true)
if [[ -z "$PY_BIN" ]]; then
  echo "python3/python not found; cannot edit JSON" >&2
  exit 1
fi

echo "开始更新 JSON 文件"
"$PY_BIN" - "$config_path" "$workers" "$threads" <<'PY'
import json
import sys
from pathlib import Path

config_file = Path(sys.argv[1])
workers = int(sys.argv[2])
threads = int(sys.argv[3])

with config_file.open("r", encoding="utf-8") as f:
    data = json.load(f)

data["workers"] = workers
data["threads"] = threads

with config_file.open("w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=4)
    f.write("\n")
PY

echo "Updated local config: $config_path"

target_dir=$(dirname "$target_path")
if ! docker exec "$container_name" mkdir -p "$target_dir" 2>/dev/null; then
  echo "⚠️ 目标目录创建失败或镜像无 mkdir，直接尝试 docker cp: $target_dir" >&2
fi

echo "开始复制文件到容器"
docker cp "$config_path" "${container_name}:${target_path}"
echo "Copied config to: ${container_name}:${target_path}"

# docker cp 报成功不等于配置生效（路径不对时它照样能“成功”地写一份没人读的副本），
# 所以回读一次，和本地逐字节比对；不一致就不重启，直接失败，别带着错配置去施压。
readback_dir=$(mktemp -d "${TMPDIR:-/tmp}/server-config-verify.XXXXXX")
verified=0
if docker cp "${container_name}:${target_path}" "$readback_dir/readback.json" 2>/dev/null; then
  if cmp -s "$config_path" "$readback_dir/readback.json"; then
    verified=1
    echo "✅ 回读校验通过: ${container_name}:${target_path} 与本地一致"
  else
    rm -rf "$readback_dir"
    echo "❌ 回读校验失败: ${container_name}:${target_path} 的内容与 $config_path 不一致（配置未生效，未重启）" >&2
    exit 1
  fi
else
  echo "⚠️ 无法回读 ${container_name}:${target_path}，跳过一致性校验" >&2
fi
rm -rf "$readback_dir"
if [[ "$verified" != 1 ]]; then
  echo "⚠️ 配置写入未经校验，请自行确认容器内 ${target_path} 已是本次内容" >&2
fi

echo "开始重启容器"
docker restart "$container_name"
echo "Restarted container: $container_name"
