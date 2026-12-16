#!/usr/bin/env bash
# ============================================================================
# container_config_path.sh —— 在容器里定位 server_config.json 的**真实**位置
#
# 只被 apply_server_config.sh / update_server_config.sh source，不单独执行。
#
# 为什么需要它：服务名推出来的目录只是约定（ai-<服务名>-serving），真机上
# 目录名常常是镜像名（ai-fs-serving-rs）。按约定 mkdir -p + docker cp 会
# “成功”地把配置写进一个新建的空目录，服务仍读旧文件 —— 压测参数没生效，
# 却看不出任何报错。所以这里按“可信度”从高到低探测，宁可用容器实况，也不
# 凭空造目录：
#
#   1. 容器镜像名（ai-fs-serving-rs → /hexapp/ai-fs-serving-rs，目录存在才算）
#   2. 调用方推导出的路径（目录已存在）
#   3. 备选路径（另一套命名约定推出来的，目录已存在）
#   4. 容器主进程的工作目录（entrypoint 通常 cd 到服务根目录）
#   5. 容器里已有的 /hexapp/*/conf/server_config.json（能唯一对上服务名才用）
#
# 容器里明明有配置文件、却一个都对不上服务名时**直接失败**并列出候选，
# 而不是继续按约定写一份没人读的配置。
#
# 接口：resolve_container_config_target <容器名> <服务名> <推导路径> [备选路径]
#   成功 → 标准输出只有一行：容器内绝对路径；依据/提示写标准错误
#   失败 → 标准输出为空，标准错误写原因（含候选列表）；返回 1
# ============================================================================

# 容器内目录是否存在：yes / no / 空（docker exec 不可用）
ccp_probe_dir() { # ccp_probe_dir <容器名> <容器内绝对路径>
  docker exec "$1" sh -c 'test -d "$1" && echo yes || echo no' _ "$2" 2>/dev/null || true
}

# 容器镜像名（失败输出空）
ccp_container_image() {
  docker inspect "$1" --format '{{.Config.Image}}' 2>/dev/null | head -1 || true
}

# 镜像名 → 容器内目录名：ai-<x>-serving[-后缀]；不像 AI 服务镜像则无输出
ccp_image_service_dir() { # ccp_image_service_dir <容器名>
  local image token
  image=$(ccp_container_image "$1")
  [ -n "$image" ] || return 1
  token=${image##*/}
  token=${token%%@*}
  token=${token%%:*}
  [ -n "$token" ] || return 1
  if [[ "$token" =~ ^ai-.+-serving([._-].*)?$ ]]; then
    echo "$token"
    return 0
  fi
  return 1
}

# 容器主进程（PID 1）的工作目录，去掉结尾斜杠
ccp_proc_root() {
  local out
  out=$(docker exec "$1" sh -c 'readlink /proc/1/cwd' _ 2>/dev/null || true)
  [ -n "$out" ] || return 1
  case "$out" in
    /*) echo "${out%/}" ;;
    *)  return 1 ;;
  esac
}

# 容器里已有的 server_config.json（每行一个容器内路径）
ccp_list_configs() {
  docker exec "$1" sh -c 'ls -d /hexapp/*/conf/server_config.json 2>/dev/null' _ 2>/dev/null || true
}

# 目录名是否对得上服务名（ai-fs-serving / ai-fs-serving-rs 都算 fs 的）
ccp_matches_service() { # ccp_matches_service <目录名> <服务名>
  local dir=$1 name=${2:-}
  [ -n "$name" ] || return 1
  [ "$dir" = "ai-${name}-serving" ] && return 0
  case "$dir" in
    ai-"${name}"-serving[-._]*) return 0 ;;
  esac
  return 1
}

# 命中一处：依据进标准错误，路径进标准输出
ccp_hit() { # ccp_hit <路径> <依据>
  echo "ℹ️ 目标路径依据: $2" >&2
  echo "$1"
  return 0
}

# ---------------------------------------------------------------------------
# resolve_container_config_target <容器名> <服务名> <推导路径> [备选路径]
# ---------------------------------------------------------------------------
resolve_container_config_target() {
  local container=$1 service=${2:-} preferred=$3 alt=${4:-}
  local image_dir candidate root path dir
  local -a found=()

  # 1) 容器镜像名就是容器里的目录：ai-fs-serving-rs → /hexapp/ai-fs-serving-rs
  if image_dir=$(ccp_image_service_dir "$container"); then
    candidate="/hexapp/${image_dir}/conf/server_config.json"
    if [ "$(ccp_probe_dir "$container" "/hexapp/${image_dir}")" = "yes" ]; then
      # 推导路径碰巧存在也别抢：镜像名才是这个容器自己的目录
      ccp_hit "$candidate" "容器镜像名 ${image_dir}"
      return 0
    fi
  fi

  # 2) 调用方推导出的路径已经存在
  if [ "$(ccp_probe_dir "$container" "${preferred%/conf/server_config.json}")" = "yes" ]; then
    ccp_hit "$preferred" "推导目录在容器内存在"
    return 0
  fi

  # 3) 备选路径（ai-<服务名>-serving 与镜像名两种约定之间换一个）
  if [ -n "$alt" ] && [ "$alt" != "$preferred" ]; then
    if [ "$(ccp_probe_dir "$container" "${alt%/conf/server_config.json}")" = "yes" ]; then
      echo "⚠️ 容器里没有 ${preferred%/conf/server_config.json}，但存在 ${alt%/conf/server_config.json} —— 改用后者" >&2
      ccp_hit "$alt" "改用容器里已有的约定目录"
      return 0
    fi
  fi

  # 4) 容器主进程的工作目录
  if root=$(ccp_proc_root "$container"); then
    if [ "$root" != "/" ] && [ "$(ccp_probe_dir "$container" "$root/conf")" = "yes" ]; then
      ccp_hit "$root/conf/server_config.json" "容器主进程工作目录 ${root}"
      return 0
    fi
  fi

  # 5) 容器里已有的配置文件，按服务名过滤
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    dir=${path#/hexapp/}
    dir=${dir%/conf/server_config.json}
    if ccp_matches_service "$dir" "$service"; then
      found+=("$path")
    fi
  done <<<"$(ccp_list_configs "$container")"

  if [ "${#found[@]}" -eq 1 ]; then
    ccp_hit "${found[0]}" "容器内已有配置（按服务名 ${service} 唯一匹配）"
    return 0
  fi
  if [ "${#found[@]}" -gt 1 ]; then
    echo "❌ 容器 $container 里有多个目录都能对得上服务名 ${service}：" >&2
    printf '     %s\n' "${found[@]}" >&2
    echo "   不确定服务读哪一个，请用 --target-path 明确指定（命令行是 --config-target-path）。" >&2
    return 1
  fi

  # 容器里有配置文件，但一个都对不上服务名：宁可失败，也不写进没人读的目录
  local existing
  existing=$(ccp_list_configs "$container")
  if [ -n "$existing" ]; then
    echo "❌ 容器 $container 里有 server_config.json，但没有一个对得上服务名 ${service}：" >&2
    printf '%s\n' "$existing" | sed 's/^/     /' >&2
    echo "   为避免把配置写进没人读的目录，请用 --target-path 指定正确路径（命令行是 --config-target-path）。" >&2
    return 1
  fi

  # 容器里一个配置都没有：可能是镜像用别的方式放配置，也可能目录还没建。
  # 这时仍按约定写（保持老的通用行为），但把话说清楚。
  echo "⚠️ 容器 $container 里没找到任何 /hexapp/*/conf/server_config.json，仍按服务名约定写入。" >&2
  echo "   若该服务的配置不在这个约定路径，请用 --target-path 显式指定。" >&2
  ccp_hit "$preferred" "按服务名约定（容器内暂无配置文件）"
  return 0
}
