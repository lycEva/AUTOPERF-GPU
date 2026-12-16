"""Config-stage contracts for apply_server_config.sh (改配置 → 复制 → 重启 → 等就绪).

Run: python3 -B -m unittest discover -s tests -p 'test_config_stage.py' -v

Docker is mocked: `exec mkdir -p`, `cp` and `restart` are recorded and the copy
lands in a temporary "container" directory. Readiness is a real TCP listener on
127.0.0.1, so the port probe is exercised for real; no container, service or GPU
is touched and no benchmark is started.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]

MOCK_DOCKER = '''
import json, os, pathlib, shutil, sys

name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
root = pathlib.Path(os.environ["MOCK_CONTAINER_ROOT"])
root.mkdir(parents=True, exist_ok=True)
events = pathlib.Path(os.environ["MOCK_EVENTS"])

def event(stage, **extra):
    payload = dict(command=name, argv=args, stage=stage, pid=os.getpid())
    payload.update(extra)
    with events.open("a", encoding="utf-8") as stream:
        print(json.dumps(payload), file=stream)

def configs():
    base = root / "hexapp"
    if not base.is_dir():
        return []
    return sorted("/hexapp/" + str(path.relative_to(base))
                  for path in base.glob("*/conf/server_config.json"))

event("start")
mode = os.environ.get("MOCK_DOCKER_MODE", "ok")
if args[:1] == ["inspect"]:
    if len(args) != 4 or args[2] != "--format":
        sys.exit("unexpected docker inspect: " + " ".join(args))
    print(os.environ.get("MOCK_IMAGE")
          or "repo.example.com/ai-" + args[1] + "-serving:test")
elif args[:1] == ["exec"]:
    if args[2:4] == ["mkdir", "-p"] and len(args) == 5:
        (root / args[4].strip("/")).mkdir(parents=True, exist_ok=True)
    elif args[2:4] == ["sh", "-c"]:
        script = args[4]
        extra = args[6:]
        if "test -d" in script:
            print("yes" if (root / extra[0].strip("/")).is_dir() else "no")
        elif "readlink" in script:
            cwd = os.environ.get("MOCK_PROC_CWD", "")
            if not cwd:
                sys.exit(1)
            print(cwd)
        elif "ls -d" in script:
            found = configs()
            for line in found:
                print(line)
            if not found:
                sys.exit(1)
        else:
            sys.exit("unexpected docker exec: " + " ".join(args))
    else:
        sys.exit("unexpected docker exec: " + " ".join(args))
elif args[:1] == ["cp"]:
    if len(args) != 3:
        sys.exit("unexpected docker cp: " + " ".join(args))
    source, dest = args[1], args[2]
    if ":" in dest:
        container, _, remote = dest.partition(":")
        if not container:
            sys.exit("docker cp destination must be CONTAINER:PATH")
        if mode == "fail_cp":
            sys.exit(6)
        target = root / remote.strip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        data = pathlib.Path(source).read_bytes()
        if mode == "corrupt_cp":
            data = data[:-3]
        target.write_bytes(data)
        event("copy-in", remote=remote)
    elif ":" in source:
        container, _, remote = source.partition(":")
        target = root / remote.strip("/")
        if mode == "fail_readback" or not target.is_file():
            sys.exit(7)
        pathlib.Path(dest).write_bytes(target.read_bytes())
        event("copy-out", remote=remote)
    else:
        sys.exit("docker cp needs one CONTAINER:PATH side: " + " ".join(args))
elif args[:1] == ["restart"]:
    if len(args) != 2:
        sys.exit("unexpected docker restart: " + " ".join(args))
    if mode == "fail_restart":
        sys.exit(7)
else:
    sys.exit("unexpected docker call: " + " ".join(args))
event("end")
'''


class Listener:
    """A real listening socket: the readiness probe must succeed for real."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.thread.start()

    def _accept_loop(self):
        while True:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return
            connection.close()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def closed_port():
    """A port that was just free: connections must be refused there."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class ApplyServerConfigTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="apply-server-config-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.project = self.base / "project"
        self.project.mkdir()
        for name in ("run_test.sh", "apply_server_config.sh", "update_server_config.sh",
                     "container_config_path.sh", "prepare_run.py", "ports.json"):
            source = ROOT / name
            self.assertTrue(source.is_file(), name + " is missing")
            shutil.copy2(source, self.project / name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.container_root = self.base / "container"
        self.container_root.mkdir()
        self.events = self.base / "events.jsonl"
        docker = self.bin / "docker"
        docker.write_text("#!" + sys.executable + "\n" + textwrap.dedent(MOCK_DOCKER).lstrip())
        docker.chmod(0o755)
        self.ports_config = self.project / "ports.json"
        self.run_dir = self.base / "run-dir"
        self.config = self.base / "server_config.json"
        self.write_config(workers=1, threads=1)
        self.env = os.environ.copy()
        self.env.update(PATH=str(self.bin) + os.pathsep + self.env.get("PATH", ""),
                        MOCK_CONTAINER_ROOT=str(self.container_root),
                        MOCK_EVENTS=str(self.events),
                        PYTHONDONTWRITEBYTECODE="1",
                        CONFIG_WAIT="30", CONFIG_SETTLE="5")
        for key in ("MOCK_DOCKER_MODE", "MOCK_IMAGE", "MOCK_PROC_CWD",
                    "TARGET_PATH", "PORT", "PORTS_CONFIG"):
            self.env.pop(key, None)

    # ---------------------------------------------------------------- helpers
    def write_config(self, workers, threads, extra=None):
        payload = {"workers": workers, "threads": threads, "keep": "untouched"}
        if extra:
            payload.update(extra)
        self.config.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def write_ports(self, mapping):
        self.ports_config.write_text(json.dumps(mapping), encoding="utf-8")

    def start_listener(self):
        listener = Listener()
        self.addCleanup(listener.close)
        return listener

    def apply(self, *args, **kwargs):
        command = ["bash", str(self.project / "apply_server_config.sh"),
                   str(self.config), "svc-c1", "fs", "2", "4", *args]
        env = dict(self.env)
        env.update(kwargs.pop("env", {}))
        return subprocess.run(command, cwd=str(self.base), env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=kwargs.pop("timeout", 40), **kwargs)

    def apply_raw(self, *args, **kwargs):
        """同 apply，但位置参数由用例自己给（换服务名 / 容器名）。"""
        command = ["bash", str(self.project / "apply_server_config.sh"), *args]
        env = dict(self.env)
        env.update(kwargs.pop("env", {}))
        return subprocess.run(command, cwd=str(self.base), env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=kwargs.pop("timeout", 40), **kwargs)

    def records(self):
        if not self.events.exists():
            return []
        return [json.loads(line) for line in self.events.read_text().splitlines()]

    def docker_stages(self):
        return [(record["argv"][0], record["stage"]) for record in self.records()]

    def container_copy(self, remote="/hexapp/ai-fs-serving/conf/server_config.json"):
        return self.container_root / remote.strip("/")

    def make_container_config(self, dir_name, workers=1, threads=2):
        """在 mock 容器里放一份“服务正在读的”配置。"""
        conf = self.container_root / "hexapp" / dir_name / "conf"
        conf.mkdir(parents=True, exist_ok=True)
        path = conf / "server_config.json"
        path.write_text(json.dumps({"workers": workers, "threads": threads}),
                        encoding="utf-8")
        return path

    def apply_fs(self, *args, container="fs-rs", **kwargs):
        """现场那个调用：--service 是短名 fs，容器目录却是镜像名。"""
        return self.apply_raw(str(self.config), container, "fs", "2", "4", *args, **kwargs)

    # ------------------------------------------------------------------ tests
    def test_success_edits_copies_restarts_waits_and_archives(self):
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        result = self.apply("--run-dir", str(self.run_dir), "--wait", "20", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)

        # 1. 本地 JSON 只改 workers/threads，其它字段保留
        local = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual((local["workers"], local["threads"]), (2, 4))
        self.assertEqual(local["keep"], "untouched")

        # 2. 复制进容器的就是改后的内容
        copied = json.loads(self.container_copy().read_text(encoding="utf-8"))
        self.assertEqual((copied["workers"], copied["threads"]), (2, 4))

        # 3. 顺序必须是「复制 → 重启」，不能先重启再拷文件
        stages = self.docker_stages()
        self.assertIn(("cp", "end"), stages)
        self.assertIn(("restart", "end"), stages)
        self.assertLess(stages.index(("cp", "end")), stages.index(("restart", "end")))
        self.assertIn(("exec", "end"), stages, "目标目录要先 mkdir -p")

        # 4. 归档：配置快照 + 本次改了什么、就绪结果
        snapshot = json.loads((self.run_dir / "server_config.json").read_text(encoding="utf-8"))
        self.assertEqual((snapshot["workers"], snapshot["threads"]), (2, 4))
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["workers"], 2)
        self.assertEqual(change["threads"], 4)
        self.assertEqual(change["container"], "svc-c1")
        self.assertEqual(change["service"], "fs")
        self.assertEqual(change["readiness"], "ok")
        self.assertEqual(change["readiness_port"], listener.port)
        self.assertEqual(change["target_path"],
                         "/hexapp/ai-fs-serving/conf/server_config.json")
        self.assertIsInstance(change["applied_at"], str)
        self.assertIn("就绪", result.stdout)

    def test_readiness_timeout_fails_and_records_the_failure(self):
        self.write_ports({"fs": closed_port()})
        result = self.apply("--run-dir", str(self.run_dir), "--wait", "1", "--settle", "0")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("未", result.stdout)
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["readiness"], "timeout")
        # 配置本身已经改完、也已经重启了：失败的是「服务没起来」，不能伪装成功
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["workers"], 2)
        self.assertIn(("restart", "end"), self.docker_stages())

    def test_wait_zero_skips_the_probe(self):
        result = self.apply("--run-dir", str(self.run_dir), "--wait", "0", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["readiness"], "skipped")
        self.assertIsNone(change["readiness_port"])

    def test_explicit_port_wins_over_ports_json(self):
        listener = self.start_listener()
        # ports.json 里根本没有 fs，说明 --port 没有回落到查表
        self.write_ports({"bsocr": listener.port + 1})
        result = self.apply("--run-dir", str(self.run_dir),
                            "--port", str(listener.port), "--wait", "20", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["readiness_port"], listener.port)

    def test_unknown_service_without_port_is_an_error(self):
        self.write_ports({"bsocr": closed_port()})
        result = self.apply("--run-dir", str(self.run_dir), "--wait", "5")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("fs", result.stdout)
        # 端口解析必须在 cp/restart 之前失败：容器不能被改过
        self.assertEqual(self.records(), [], "解析失败时不应碰 docker")
        self.assertFalse((self.run_dir / "config_change.json").exists())

    def test_unresolvable_service_fails_before_the_container_is_touched(self):
        # 镜像名不在 ports.json 里：先报端口错，绝不能先 cp+restart 再报错
        self.write_ports({"bsocr": closed_port()})
        result = self.apply_raw(str(self.config), "svc-rs", "ai-nosuch-serving-rs", "2", "4",
                                "--run-dir", str(self.run_dir), "--wait", "5")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("没有服务名", result.stdout)
        self.assertEqual(self.records(), [], "解析失败时不应碰 docker")
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["workers"], 1,
                         "本地配置也不该被改")

    def test_restart_failure_stops_before_the_probe(self):
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        result = self.apply("--run-dir", str(self.run_dir),
                            env={"MOCK_DOCKER_MODE": "fail_restart"})
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("改服务配置失败", result.stdout)
        self.assertNotIn(("restart", "end"), self.docker_stages())
        self.assertFalse((self.run_dir / "config_change.json").exists())

    def test_cp_failure_is_not_reported_as_success(self):
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        result = self.apply("--run-dir", str(self.run_dir),
                            env={"MOCK_DOCKER_MODE": "fail_cp"})
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("改服务配置失败", result.stdout)

    def test_custom_target_path_is_honoured(self):
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        result = self.apply("--target-path", "/opt/app/conf/server_config.json",
                            "--run-dir", str(self.run_dir), "--wait", "20", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)
        copied = json.loads(self.container_copy("/opt/app/conf/server_config.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual((copied["workers"], copied["threads"]), (2, 4))
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["target_path"], "/opt/app/conf/server_config.json")

    def test_image_style_service_name_uses_its_own_container_dir(self):
        # 现场实况：容器里目录是 /hexapp/ai-fs-serving-rs（没有 -serving 后缀）
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        result = self.apply_raw(str(self.config), "svc-rs", "ai-fs-serving-rs", "2", "4",
                                "--run-dir", str(self.run_dir), "--wait", "20", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)
        copied = json.loads(
            (self.container_root / "hexapp/ai-fs-serving-rs/conf/server_config.json")
            .read_text(encoding="utf-8"))
        self.assertEqual((copied["workers"], copied["threads"]), (2, 4))
        self.assertFalse(self.container_copy().exists(),
                         "不应写到 ai-fs-serving 这个约定目录")
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["target_path"],
                         "/hexapp/ai-fs-serving-rs/conf/server_config.json")
        # 端口仍按归一化后的服务名查表（fs）
        self.assertEqual(change["readiness_port"], listener.port)

    def test_missing_image_dir_falls_back_to_the_serving_convention(self):
        # --service ai-bsocr-serving-rs 而容器里的目录其实是 ai-bsocr-serving：
        # 探测到前者不存在就改用后者，不把配置写到新建的空目录里
        listener = self.start_listener()
        self.write_ports({"bsocr": listener.port})
        real = self.container_root / "hexapp/ai-bsocr-serving/conf"
        real.mkdir(parents=True)
        result = self.apply_raw(str(self.config), "bsocr_3", "ai-bsocr-serving-rs", "2", "4",
                                "--run-dir", str(self.run_dir), "--wait", "20", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)
        copied = json.loads((real / "server_config.json").read_text(encoding="utf-8"))
        self.assertEqual((copied["workers"], copied["threads"]), (2, 4))
        self.assertFalse((self.container_root / "hexapp/ai-bsocr-serving-rs").exists(),
                         "不应在错误目录里新建一棵树")
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["target_path"],
                         "/hexapp/ai-bsocr-serving/conf/server_config.json")
        self.assertIn("改用后者", result.stdout)

    def test_derived_dir_that_exists_is_used_as_is(self):
        listener = self.start_listener()
        self.write_ports({"bsocr": listener.port})
        own = self.container_root / "hexapp/ai-bsocr-serving-rs/conf"
        own.mkdir(parents=True)
        result = self.apply_raw(str(self.config), "bsocr_3", "ai-bsocr-serving-rs", "2", "4",
                                "--run-dir", str(self.run_dir), "--wait", "20", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)
        copied = json.loads((own / "server_config.json").read_text(encoding="utf-8"))
        self.assertEqual((copied["workers"], copied["threads"]), (2, 4))
        self.assertNotIn("改用后者", result.stdout)

    def test_explicit_target_path_skips_the_probe(self):
        listener = self.start_listener()
        self.write_ports({"bsocr": listener.port})
        result = self.apply_raw(str(self.config), "svc-c1", "bsocr", "2", "4",
                                "--target-path", "/opt/app/conf/server_config.json",
                                "--run-dir", str(self.run_dir), "--wait", "20", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)
        probes = [r for r in self.records()
                  if r["argv"][:3] == ["exec", "svc-c1", "sh"]]
        self.assertEqual(probes, [], "显式 --target-path 时不该再去探测")

    def test_glob_service_name_derives_the_dir_from_the_resolved_key(self):
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        result = self.apply_raw(str(self.config), "svc-c1", "fs*", "2", "4",
                                "--run-dir", str(self.run_dir), "--wait", "20", "--settle", "0")
        self.assertEqual(result.returncode, 0, result.stdout)
        copied = json.loads(self.container_copy().read_text(encoding="utf-8"))
        self.assertEqual((copied["workers"], copied["threads"]), (2, 4))
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["target_path"], "/hexapp/ai-fs-serving/conf/server_config.json")

    def test_undeducible_service_name_asks_for_target_path(self):
        # 名字里只有通配符、ports.json 也查不到：明确要 --target-path，不猜路径
        self.write_ports({"bsocr": closed_port()})
        result = self.apply_raw(str(self.config), "svc-c1", "zz*", "2", "4",
                                "--port", "1234", "--wait", "0", "--run-dir", str(self.run_dir))
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("--target-path", result.stdout)
        self.assertEqual(self.records(), [], "推导失败时不应碰 docker")

    def test_argument_validation_rejects_bad_input_before_touching_docker(self):
        cases = {
            "relative target path": ["--target-path", "opt/app/conf.json"],
            "colon in target path": ["--target-path", "/opt/app/conf:wrong.json"],
            "negative wait": ["--wait", "-1"],
            "non-numeric settle": ["--settle", "abc"],
            "out of range port": ["--port", "70000"],
            "unknown option": ["--nope", "1"],
        }
        for label, extra in cases.items():
            with self.subTest(label):
                result = self.apply(*extra)
                self.assertNotEqual(result.returncode, 0, label + ": " + result.stdout)
        self.assertEqual(self.records(), [], "no docker call may happen on bad arguments")

    def test_missing_config_file_is_an_error(self):
        self.config.unlink()
        result = self.apply("--wait", "0")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("不存在", result.stdout)

    # ------------------------------------- 现场问题：短服务名 vs 镜像名目录
    def test_container_image_dir_wins_over_the_serving_convention(self):
        # 现场：容器 fs-rs 跑 ai-fs-serving-rs，调用方只给 --service fs。
        # 以前按约定写 /hexapp/ai-fs-serving（新建的空目录），服务读的还是旧配置，
        # 参数完全没生效却没有任何报错。
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        real = self.make_container_config("ai-fs-serving-rs")
        result = self.apply_fs("--run-dir", str(self.run_dir), "--wait", "20", "--settle", "0",
                               env={"MOCK_IMAGE":
                                    "repo.hexops.cn/ai-app-docker/ai-fs-serving-rs:3.0.0-cu124"})
        self.assertEqual(result.returncode, 0, result.stdout)
        copied = json.loads(real.read_text(encoding="utf-8"))
        self.assertEqual((copied["workers"], copied["threads"]), (2, 4))
        self.assertFalse(self.container_copy().exists(),
                         "不应按约定新建 ai-fs-serving，那个目录没人读")
        change = json.loads((self.run_dir / "config_change.json").read_text(encoding="utf-8"))
        self.assertEqual(change["target_path"],
                         "/hexapp/ai-fs-serving-rs/conf/server_config.json")
        self.assertIn("容器镜像名", result.stdout)

    def test_stray_convention_dir_does_not_steal_the_config(self):
        # 上一次错误运行留下的 /hexapp/ai-fs-serving 还在：不能再被它抢走
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        real = self.make_container_config("ai-fs-serving-rs")
        stray = self.make_container_config("ai-fs-serving", workers=9, threads=9)
        result = self.apply_fs(env={"MOCK_IMAGE": "ai-fs-serving-rs:3.0.0"})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(real.read_text(encoding="utf-8"))["workers"], 2)
        self.assertEqual(json.loads(stray.read_text(encoding="utf-8"))["workers"], 9,
                         "错误的目录必须原样不动")

    def test_proc_cwd_resolves_a_generic_base_image(self):
        # 基础镜像（不是 ai-<x>-serving）时用容器主进程的工作目录兜底
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        real = self.make_container_config("ai-fs-serving-rs")
        result = self.apply_fs(env={
            "MOCK_IMAGE": "repo.hexops.cn/ai-runtime-docker/xdp-ubuntu2204-base:1.0.0",
            "MOCK_PROC_CWD": "/hexapp/ai-fs-serving-rs"})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(real.read_text(encoding="utf-8"))["threads"], 4)
        self.assertIn("主进程工作目录", result.stdout)

    def test_ambiguous_config_dirs_fail_before_copy(self):
        # 两个目录都对得上 fs、又没有更可信的线索：宁可失败，也不猜
        self.write_ports({"fs": self.start_listener().port})
        # 推导出的 ai-fs-serving 不存在，但有两个 -rs 变体，谁都不敢替服务选
        self.make_container_config("ai-fs-serving-rs")
        self.make_container_config("ai-fs-serving-rs2")
        result = self.apply_fs(env={
            "MOCK_IMAGE": "repo.hexops.cn/ai-runtime-docker/xdp-ubuntu2204-base:1.0.0"})
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("多个目录", result.stdout)
        self.assertNotIn(("cp", "end"), self.docker_stages())
        self.assertNotIn(("restart", "end"), self.docker_stages())
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["workers"], 1,
                         "拿不准的时候本地配置也不该被改")

    def test_copy_that_does_not_match_fails_before_restart(self):
        # docker cp 报成功但写进去的内容不对：最后一步回读校验必须拦住，不能重启
        self.write_ports({"fs": self.start_listener().port})
        self.make_container_config("ai-fs-serving-rs")
        result = self.apply_fs(env={"MOCK_IMAGE": "ai-fs-serving-rs:3.0.0",
                                    "MOCK_DOCKER_MODE": "corrupt_cp"})
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("回读校验失败", result.stdout)
        self.assertNotIn(("restart", "end"), self.docker_stages())

    def test_unreadable_readback_only_warns(self):
        # 镜像里没有回读手段不是错误：告警后照常重启
        listener = self.start_listener()
        self.write_ports({"fs": listener.port})
        self.make_container_config("ai-fs-serving-rs")
        result = self.apply_fs(env={"MOCK_IMAGE": "ai-fs-serving-rs:3.0.0",
                                    "MOCK_DOCKER_MODE": "fail_readback"})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("跳过一致性校验", result.stdout)
        self.assertIn(("restart", "end"), self.docker_stages())

    def test_usage_is_printed_when_arguments_are_missing(self):
        result = subprocess.run(["bash", str(self.project / "apply_server_config.sh"),
                                 str(self.config), "svc-c1"],
                                cwd=str(self.base), env=self.env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Usage", result.stdout)


if __name__ == "__main__":
    unittest.main()
