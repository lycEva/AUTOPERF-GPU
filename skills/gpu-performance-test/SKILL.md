---
name: "gpu-performance-test"
description: "通过 SSH MCP 使用 GPU_TOOL/gputest：按服务器和登录用户初始化、查看或修改独立配置，按接口匹配 JMX，执行 NVIDIA GPU/JMeter 单次或批量性能测试、多容器监控、结果重绘与分析，并按模板生成 HTML 和 DOC 性能测试报告。"
---

# GPU_TOOL 通用性能测试

## 适用范围与调用

用于 Linux + Docker + NVIDIA GPU 上的 GPU_TOOL（gputest）工作流。服务器、SSH 用户、工具位置、JMeter/JDK、JMX、测试数据、容器、服务端口与结果目录均从目标环境和当前用户配置解析。跨服务器、跨用户复用的是流程；目标机器仍须有工具、数据、依赖与相应权限。DCU/ROCm、Windows 原生监控或非 Docker 运行方式需要对应工具实现，不能把 NVIDIA 命令直接套用。

识别意图：初始化配置、查看配置、修改配置、检查环境、运行压测、批量测试、仅监控、重绘、分析历史结果或生成性能测试报告。只做用户要求的分支。用户已提供或配置已明确的参数直接使用；仅询问会影响下一步的缺失项。创建 skill、初始化或检查环境本身不授权启动业务压测。用户已明确要求的压测、配置调整或批次直接推进，不重复索要确认。

本 skill 自包含，不依赖某次会话、固定地址、固定账号或作者目录；不内置 SSH 密码、密钥内容、业务 token 或数据集。

## 1. 选择连接并识别环境

通过工具发现加载当前可用的 SSH MCP 工具。支持 `ssh_list`、`ssh_connect`、`ssh_exec`、`ssh_file_read/write`、`ssh_shell_open/write/read` 等实际提供者；工具前缀由当前连接器决定，不写死某个 MCP 命名空间。

先 `ssh_list`，按用户指定的服务器及登录账号选择会话。多个账号可连同一机器，不能只按 IP 随意取一个。`session_id` 是临时连接句柄，不作为持久配置键。无匹配连接时，用用户提供的用户名及 MCP 已配置的认证方式建立会话；缺认证信息时只问连接信息，不猜账号或口令。按连接器的主机密钥验证机制连接。

在目标服务器用只读命令取得 `id -un`、`hostname`、`$HOME`、`$XDG_CONFIG_HOME`（若有）、可读的 `/etc/machine-id`、当前目录、Python/Docker/Java/JMeter 路径。结合 SSH 地址与端口核对实际用户及目标机器。代理命令或跳板连接时，以实际目的主机身份为准。

完成条件：确定本轮服务器、SSH 端口、实际登录用户和 HOME；所有服务器命令均通过匹配的 SSH 会话执行。若 Docker 指向远程 daemon，确认 Docker 进程 PID、宿主机 `/proc` 与 `nvidia-smi` 属于同一机器；该采样器依赖三者同机，不能混用。

## 2. 解析每服务器、每用户配置

配置放在目标服务器当前用户的配置目录：`${XDG_CONFIG_HOME:-$HOME/.config}/gpu-performance-test/<host-key>/profiles.json`。键的唯一算法：`parts=[ssh_address, ssh_port, username, hostname, machine_id]`，端口为整数，其余字段为去掉命令输出末尾换行后的字符串；machine-id 不可读用空字符串。对 `json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")` 做 SHA-256，取十六进制前 16 位作为 `host-key`。这样即使 HOME 通过 NFS 共享，也不会混用不同服务器的配置。地址换别名产生新键时，核对身份后显式迁移，保留原配置。

首次不存在：发现工具和运行环境，收集缺失项，然后创建个人配置。查看配置：读取并展示当前主机及 profile。修改配置：仅合并用户指定字段，保留其他 profile；配置目录权限 700、文件 600，以同目录临时文件校验后原子替换，保留更新前备份。使用 JSON 数据解析，禁止 `source`、`eval` 配置文件。配置初始化不修改 GPU_TOOL 的共享文件、系统 PATH 或系统安装。

结构如下，示例路径只是字段形状，初始化时必须替换为该用户的真实路径；可选项为空表示不使用：

```json
{
  "schema_version": 1,
  "identity": {
    "ssh_address": "<host>", "ssh_port": 22,
    "username": "<login-user>", "hostname": "<hostname>",
    "machine_id": "<readable-machine-id-or-empty>", "home": "<remote-home>"
  },
  "active_profile": "default",
  "profiles": {
    "default": {
      "tool_dir": "/absolute/path/GPU_TOOL",
      "work_dir": "/absolute/path/my-benchmarks",
      "jmeter_bin": "/absolute/path/apache-jmeter/bin/jmeter",
      "java_home": "",
      "jmx_dirs": ["/absolute/path/my-jmx"],
      "dataset_roots": ["/absolute/path/my-data"],
      "results_root": "/absolute/path/my-results",
      "ports_config": "/absolute/path/my-ports.json",
      "defaults": {"warmup_s": 0, "monitor_interval_s": 0.3, "monitor_timeout_s": 2},
      "services": {
        "example-service": {
          "container": "example-container",
          "port": 8080,
          "jmx": "/absolute/path/my-jmx/example.jmx",
          "monitor_containers": ["example-container"],
          "server_config_template": "",
          "container_config_path": ""
        }
      }
    }
  }
}
```

上述 `defaults` 不包含负载并发数和正式时长；从用户本轮请求或已明确保存的个人默认值取这两项，缺失时询问，不能把示例值当作真实负载。服务信息可按需填写，未知容器、端口和模板留待首次使用时解析，不能创建虚假的 example 服务。`ports_config` 是远程宿主机的个人扁平 JSON 映射，如 `{"my-service":8080}`，不是容器内部文件。已有共享端口表可读取并复制到个人位置，后续只更新个人副本。

每次使用配置前比对身份。参数优先级：本轮显式参数 > 指定 profile 的服务字段 > profile 默认字段 > 工具本身默认值。临时覆盖默认不写回；用户要求记住或修改默认值时再持久化。首次或切换 profile 后验证路径权限、字段类型和端口范围，旧版 schema 先备份再迁移。保存配置只记录非秘密信息；认证交给 SSH MCP 或用户现有凭据机制。

## 3. 发现工具与只读预检

依次用本轮路径、profile 的 `tool_dir`、远端 `GPUTEST_HOME`、`command -v gputest` 的软链目标定位工具。均失败时在用户提供目录或 HOME 下的有限深度搜索 `bin/gputest`/`run_test.sh`；多个候选列出路径及版本，不全盘扫描或猜测作者目录。找到后核实所需文件可读、各级目录可遍历。工具未部署时说明需提供工具目录或安装来源；只有用户要求部署时才复制/安装。

默认直接调用 `bash "$TOOL_DIR/bin/gputest"`，免安装、免 root，不要求 SSH 非交互 shell 读取 `.bashrc`。旧目录无 CLI 时，核对 README/源码后使用 `bash "$TOOL_DIR/run_test.sh"`、对应 Python 入口和 `apply_server_config.sh`。用户要求安装命令时可用 `bash "$TOOL_DIR/install.sh" --prefix "$HOME/.local/bin"`；系统级安装由用户明确要求。共享工具权限不足时使用经授权可读的个人副本或请求管理员授予必要访问权限，不通过全局放宽权限解决。

每次 SSH exec 都是新 shell：使用绝对路径，在同一命令内显式设置 `GPUTEST_HOME`、`JMETER`，若配置了 JDK 同时设置 `JAVA_HOME` 和当前命令的 PATH。不依赖前一次 `cd`/`export` 或 SSH `env` 参数被服务端接受。路径与参数按 shell 单引号规则转义，复杂数据通过 stdin 或 JSON 文件传递；用 Bash 参数数组组装命令。

执行前清除继承的 `SERVICE PORT PORTS_CONFIG WARMUP MONITOR_CONTAINERS MONITOR_INTERVAL MONITOR_TIMEOUT SERVER_CONFIG CONFIG_WORKERS CONFIG_THREADS CONFIG_TARGET_PATH CONFIG_WAIT CONFIG_SETTLE TARGET_PATH`，再显式传入本次参数，避免环境残留触发配置重启或错误端口。工具的 run 流程使用 `python3`，不能仅凭设置 `PYTHON_BIN` 就认定全链路换了解释器。

只读检查顺序：读取版本和相关 `--help`；运行 `doctor`；核实 Python 3.7+、Java/JMeter 可执行、Docker 可访问、NVIDIA 查询实际成功、librsvg/Cairo 可绑定、目标容器运行状态、目标端口映射及目录读写权限。`doctor` 对 JMeter 主要检查路径，对 NVIDIA 主要检查命令存在，仍需验证 `java -version`、`"$JMETER_BIN" -v` 和 `nvidia-smi` 的退出码。其 JMeter 搜索范围与 run 脚本不同，始终传实际 `JMETER` 绝对路径。

如有个人端口表，执行 `services --ports-config "$PORTS_CONFIG"`。Docker 仅取必要 inspect 字段（镜像、状态、端口、挂载、WorkingDir），避免整份输出包含环境秘密。完成条件：所选功能的依赖、权限、端口及工具支持的选项均已核实。仅分析已有数据不要求 Docker/GPU；仅重绘不要求 JMeter，但要求绘图库。

## 4. 匹配接口并检查 JMX 与数据

从本轮指定 JMX、服务绑定 JMX 或 `jmx_dirs` 查找。按文件名和 XML 中的采样器名称、`HTTPSampler.path` 匹配接口；多个候选时展示差异，只询问歧义项。区分容器精确名称、端口表的服务 key 和接口路径，三者不可互相替代。

用 XML 解析器检查启用的采样器、ThreadGroup、HTTP 目标、端口、协议、请求体、CSVDataSet、IncludeController、上传文件、脚本和外部依赖。对 `${...}`、JMeter 属性、CSV 变量链追踪其赋值来源。确认文件在远端当前用户下可读；抽样检查 CSV/数据文件中引用的二级文件路径，输出时避开凭据和敏感样本内容。

重要迁移边界：GPU_TOOL 只把 CSVDataSet 与 IncludeController 的普通相对路径按模板目录转成绝对路径，不迁移旧绝对路径，不自动替换 HTTP 域名、上传路径或表达式内部的数据路径。需要适配时，在个人工作目录创建独立 case 目录、保留原 JMX 的目录结构或改为经过核实的绝对路径，再用 XML 修改副本并校验。原模板及共享数据保持可复用。不能用全文件替换误改请求体或鉴权信息。

`--service` 在 run 中始终必传，即使有 `--port`。个人端口表显式传入 `--ports-config`，实际端口不同再用 `--port` 覆盖；端口表仍必须存在、是可解析的有效 JSON。服务 key 优先使用已解析的精确名称；glob 必须引用，只有唯一匹配才采用。镜像名可按工具规则归一化，但容器仍传精确名称。

端口参数会改写所有自身启用的 HTTP 采样器端口。多目标、多端口、脚本发请求或复杂控制器 JMX 先核对工具能力，不能把不同服务端口统一后继续。资源监控容器必须对应真正处理请求的服务；该工具的配置就绪探测固定访问 SSH 宿主机 `127.0.0.1:<port>`，因此配置模式要求此处实际可达且对应目标服务，远程 HTTP 目标不可误配为本机容器。

当前 run 链还会调用旧 `update_jmx_pid.py`，它扫描所有 stringProp 的 `pid=<数字>` 与 `grep <数字>` 并可能替换为容器进程 PID。预检必须定位这些匹配的语义；若属于合法业务参数、URL、请求体或业务脚本，先核实此版本是否能安全跳过旧替换步骤，或选择经验证的等价执行入口，再开始压测。不能删除合法业务字段以绕过检查，不能声称工具必定原样保留请求内容。

默认为每个 case 使用一个启用的普通 ThreadGroup。零预热的工具实现虽允许多组，传入线程数会逐个应用到普通 ThreadGroup；用户需要多组时，核实每组线程数、串行/并行关系和实际总并发，再报告负载。预热要求恰好一个启用的普通 ThreadGroup、可识别的线性执行结构及启用采样器；串行计划、控制器或其他不支持类型按源码限制处理。正式时长不包含预热，总施压时间为两者之和。零预热也要检查线程组循环、调度器与实际持续时间，防止模板有限循环导致提前结束。

完成条件：明确一个 case 的服务器/profile、接口/JMX、数据、HTTP 目标、服务/容器/端口、JMeter 并发、正式时长、预热及监控容器；跨环境路径已全部验证。缺失的真实测试参数不能由示例补齐。

## 5. 按请求执行分支

### 单次与批量压测

下面变量是已解析的本轮值，不是工具额外参数。路径均指远程宿主机；在同一 Bash 命令/持久 shell 中准备变量、清除残留环境、切到 `WORK_DIR` 并设置环境，然后执行：

```bash
export GPUTEST_HOME="$TOOL_DIR" JMETER="$JMETER_BIN"
args=(run "$JMX" "$CASE_RESULTS_ROOT" "$CONTAINER" "$JMETER_THREADS" "$DURATION_S"
      --service "$SERVICE_NAME" --ports-config "$PORTS_CONFIG"
      --warmup "$WARMUP_S" --monitor-containers "$MONITOR_CSV"
      --monitor-interval "$INTERVAL_S" --monitor-timeout "$TIMEOUT_S")
# 有本轮端口覆盖时：args+=(--port "$PORT")
bash "$TOOL_DIR/bin/gputest" "${args[@]}"
```

JMeter 线程数与服务 `workers`/`threads` 是独立维度，不相互推算。正并发、正正式时长、非负整数预热；间隔/超时为有限正数；端口为 1–65535。tool run 会在结果根目录内创建唯一 `run_<container>_<timestamp>_<random>/`。每个 case 使用独立结果根，取工具实际输出的本次路径，不能简单挑目录中“最新”的一次。

用户要求批量时，先形成明确的 case 矩阵并按顺序执行；每项包含接口、容器、负载及可选服务配置。默认串行以便比较；只有用户要求并行且资源影响已明确时并发。同容器改配置和压测串行，避免下一项重启破坏上一项。A 调用 B 用一次压测加 `--monitor-containers A,B`；互不相关服务分别运行。每项留独立日志、退出码及结果索引，一项失败保留证据并按用户策略处理后续项。

### 调整服务配置

仅当用户要求调整 workers/threads 或运行配置矩阵时启用配置模式。这会修改传入的宿主机 JSON、复制进容器并重启容器。先核实目标配置的真实位置，将本地模板复制为本 case 的可写配置副本；归档变更前的容器配置及可用于恢复的路径。配置含秘密时保留在当前用户受限目录，展示摘要时脱敏。

确认容器实际读取的位置，非标准目录始终显式传 `--config-target-path`；不能把工具猜到的 `/hexapp/...` 目录当作已验证路径。镜像名、挂载、主进程 cwd 可帮助定位；多个配置候选只问路径歧义。已有业务配置的必要字段必须保留，不能只造一个 workers/threads 两字段 JSON。

在上面的 `args` 添加完整三项：`--server-config "$CASE_CONFIG" --config-workers "$WORKERS" --config-threads "$SERVICE_THREADS"`；可追加 `--config-target-path "$TARGET_PATH" --config-wait "$WAIT_S" --config-settle "$SETTLE_S"`。wait/settle 为非负整数，默认 wait=30、settle=5；启动慢按实况增加等待。配置后压测默认 wait>0，核实归档 `config_change.json.readiness=="ok"`。wait=0 会跳过 TCP 就绪检查，只有用户明确要求时采用，并报告“配置已修改，就绪未验证”，不能将 readiness=skipped 视为已就绪。workers/threads 允许非负整数仍须符合服务本身约束。三个配置参数要么齐全，要么都不传。

仅改配置使用 `config "$CASE_CONFIG" "$CONTAINER" "$SERVICE_NAME" "$WORKERS" "$SERVICE_THREADS" --target-path "$TARGET_PATH" --ports-config "$PORTS_CONFIG" --wait "$WAIT_S" --settle "$SETTLE_S" --run-dir "$ARCHIVE_DIR"`；端口覆盖用 `--port`。注意该分支用 `--target-path`/`--wait`/`--settle`，run 分支用 `--config-*`。就绪失败即停，读取容器日志和归档；配置失败可能已发生修改/重启，不能声称未改动或自动恢复。按用户要求恢复并核实恢复结果。

### 仅监控与重绘

仅监控调用 `monitor --container "$MONITOR_CSV" --duration "$DURATION_S" --interval "$INTERVAL_S" --timeout "$TIMEOUT_S" --output-dir "$NEW_MONITOR_DIR"`，目录必须是新的。独立监控通常不传 `--warmup`：此选项依赖 JMeter 创建的 measurement_window.json，单独设置会等待测量窗口。不给 duration 会持续运行，只有用户要求持续监控时采用。

重绘调用 `plot "$METRICS_CSV" --output-dir "$NEW_PLOTS_DIR"`，由同一 gputest 入口执行。绘图失败保留原 CSV，修复依赖后只重绘。无需重跑业务压测。分析历史结果直接读取指定运行目录，不触发压测。

### 长任务生命周期

SSH `ssh_exec` 默认约 30 秒，超时可能杀死远端进程。压测与长监控使用持久 `ssh_shell_open`，逐次短读 `ssh_shell_read`/`read_cursor`，保持用户能看到进度。会话内按 job ID 创建独立日志和退出码文件，wrapper 仅在工具及其子进程结束后写退出码。不要用短 exec 启动后就把超时当完成，也不要仅凭已打印 PID 判成功。

如果连接器无持久 shell，按用户明确的后台任务意图使用可跟踪的服务器任务机制，记录启动器 PID、工具 PID/进程组、日志和退出码。启动成功后返回 job ID 与状态，继续跟踪直至用户要求的终点；断线后先核实进程和产物，不能盲目重启同一测试。取消时对本次工具生命周期管理进程发 TERM/INT 并等待收尾，不用 `pkill jmeter` 或清理其他用户任务。采样预检失败应不施压；监控意外退出时工具会停止 JMeter。

## 6. 验证与报告

按执行分支核对真实退出码、日志与必要产物。run 检查 `plan.jmx`、`result.jtl`、`jmeter.log`、`report/`、`metrics.csv`、`monitor.log`、`monitor_status.json`、`ready.json`、`plots/summary.json` 和 5 张 PNG；配置加压测还有 `server_config.json`/`config_change.json`，预热还有 `measurement_window.json`。独立 monitor 检查 CSV、ready/status JSON、图和摘要，不要求 JMeter 文件或自动生成的 monitor.log。仅 config 检查配置回读、就绪状态和指定归档目录的两份配置文件。仅 plot 检查图、摘要和源 CSV 保留。失败时允许只有部分产物，保留并报告停在哪个阶段。HTTP 报告缺失、绘图失败、监控失败与请求失败分别说明。

包含监控的分支校验 `ready.json.ok`、`monitor_status.json.healthy`、`failed_samples`、`fatal_error`、状态分布和有效采样数；预热必须 `measurement_completed=true`。warmup=0 的 run 监控通常包含 JMeter 启动前预检和报告生成阶段，应说明窗口差别，不能声称与请求窗口严格一致。目标间隔不等于实际采样频率，结合 `overruns`、时间戳及 `sample_duration_s` 判断。

压测及对应历史分析中，JMeter 退出码 0 不代表所有请求成功。解析 JTL 的实际 CSV/XML 格式与 `success`/响应码/断言，核实样本数、失败数、响应标签和测量覆盖时间。按接口报告吞吐、错误率、平均时延及 P50/P90/P95/P99，写明单位与统计范围；字段不足就说明不能计算。吞吐区分正式配置窗口和实际观测窗口，分位数写明算法。多采样器按 label 分组，避免把子请求数直接当业务 TPS。由原始数据计算，不能从曲线形状猜数值。

资源指标口径：`cpu_pct` 是容器服务进程树 CPU 增量利用率，多核可超过 100%；`memory_gib` 为进程树 RSS 合计，共享页可能重复计算；`vram_mib` 为容器占卡进程显存 MiB；`vram_pct` 名称虽含 vram，实际来自 nvidia-smi pmon 的 SM 利用率累加，并非显存容量占比，多卡/多进程也可能超过 100%。不依赖旧 ServerAgent/PerfMon 7777 端口。

`timeout/error/partial` 的缺失值保留为空，不补零；`no_gpu_processes` 表示未发现匹配占卡进程，需结合服务预期判断，不直接判业务成功或失败。`plots/summary.json` 的峰值是跨行/容器的最大值，按 `peak_container` 归属；需要每容器均值、峰值等时从 CSV 分组计算。峰值时间与阶段一同说明。

最终用中文说明服务器/profile、接口与负载、JMeter 线程和服务配置、执行状态、主要性能结果、采样质量及实际结果位置。明确区分“仅预检通过”“仍在运行”“已完成且验证通过”“失败/数据不完整”。有本地可交付文件时提供文件卡片；远端路径说明所在服务器，不能伪装成可直接打开的本地链接。多环境比较时标明 GPU、JDK/JMeter、模型/镜像版本、数据集及配置差异，数据不可比就说明原因。

## 7. 生成性能测试报告

用户要求写报告、按模板汇总批次或从历史结果生成报告时，先读 [报告生成规则](references/report.md)，使用 [HTML 母版](assets/report.html)、[Word 排版脚本](scripts/report_docx.py) 和 [DOC 导出脚本](scripts/export_doc.ps1)。按第 6 节核对证据。仅生成报告时只读指定结果，不启动测试、改配置、重绘或补采。本地材料齐全时无需 SSH。

- 默认交付同名独立 HTML 和真实 Word 97–2003 二进制 DOC，沿用模板封面、五章和蓝色表头。批量结果另存逐次 CSV 或 JSON 供复核。
- 各结果表保留显存峰值（MiB）并链接至对应场景。GPU SM 利用率（`vram_pct`）与显存用量（`vram_mib`）分列，禁止将 SM 利用率写作显存容量占比。
- 每个场景直接展示本次 `plots/` 全部原始 PNG。每张图前依次列峰值、单位、时间、阶段及所属容器，再用同一 `metrics.csv` 的有效样本写简短量化趋势。证据不足明确标注。正文不显示轮次编号，不单列“监控图说明”“响应时间与执行结果”或“资源峰值和运行记录”。

## 故障分流

依赖或权限不足：报告具体失败项，在用户范围内修正路径或配置，系统级安装/权限调整按用户请求处理。端口/服务不匹配：检查个人映射、Docker 发布端口与 JMX，修正显式参数。数据文件缺失：修复个人 JMX 副本与数据映射后再运行。配置后不就绪：查看目标路径、有效配置及容器日志，不继续施压。监控 timeout/partial：检查 PID 与 `/proc` 可见性、驱动查询、采样耗时，必要时由实测调整 interval/timeout。绘图失败：保留数据并仅重绘。测试中断：核实本次进程、退出码和测量窗口后再决定是否重跑。

版本适配以目标服务器当前 README、help 和源码为准。此流程基于 gputest 1.1.0 接口；任何机器版本不同先核对选项与能力，不把已安装命令名视为功能完全相同的保证。
