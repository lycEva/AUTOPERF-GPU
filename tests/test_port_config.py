"""Service-port contracts: ports.json (service -> port) and the required --service.

Run: python3 -B -m unittest discover -s tests -p 'test_port_config.py' -v
Only synthetic JMX files are used; no JMeter run and no service traffic.

ports.json is a flat mapping of service name -> port. There is no default port
and no container-name mapping: the service name must be passed with --service.
"""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from prepare_run import (container_service_dir, default_target_path, prepare,
                         resolve_service_name, service_name_candidates)

PORT_PROP = "HTTPSampler.port"
TEMPLATE_PORT = 58096


def fixture(path):
    """One enabled and one disabled HTTP sampler, both on TEMPLATE_PORT."""
    root = ET.Element("jmeterTestPlan", version="1.2", properties="5.0", jmeter="5.4.1")
    top = ET.SubElement(root, "hashTree")
    plan = ET.SubElement(top, "TestPlan", guiclass="TestPlanGui", testclass="TestPlan",
                         testname="plan", enabled="true")
    ET.SubElement(plan, "boolProp", name="TestPlan.serialize_threadgroups").text = "false"
    plan_tree = ET.SubElement(top, "hashTree")
    group = ET.SubElement(plan_tree, "ThreadGroup", guiclass="ThreadGroupGui",
                          testclass="ThreadGroup", testname="tg", enabled="true")
    main = ET.SubElement(group, "elementProp", name="ThreadGroup.main_controller",
                         elementType="LoopController", guiclass="LoopControlPanel",
                         testclass="LoopController", enabled="true")
    ET.SubElement(main, "boolProp", name="LoopController.continue_forever").text = "false"
    ET.SubElement(main, "intProp", name="LoopController.loops").text = "-1"
    for name, value in (("num_threads", 1), ("duration", 9), ("ramp_time", 0), ("delay", 0)):
        ET.SubElement(group, "stringProp", name="ThreadGroup." + name).text = str(value)
    ET.SubElement(group, "boolProp", name="ThreadGroup.scheduler").text = "false"
    group_tree = ET.SubElement(plan_tree, "hashTree")
    for name, enabled in (("on", "true"), ("off", "false")):
        sampler = ET.SubElement(group_tree, "HTTPSamplerProxy", guiclass="HttpTestSampleGui",
                                testclass="HTTPSamplerProxy", testname=name, enabled=enabled)
        ET.SubElement(sampler, "stringProp", name="HTTPSampler.domain").text = "127.0.0.1"
        ET.SubElement(sampler, "stringProp", name=PORT_PROP).text = str(TEMPLATE_PORT)
        ET.SubElement(sampler, "stringProp", name="HTTPSampler.protocol").text = "http"
        ET.SubElement(group_tree, "hashTree")
    ET.ElementTree(root).write(str(path), encoding="utf-8", xml_declaration=True)
    return path


class PortConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="port-config-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.template = fixture(self.base / "source.jmx")
        self.out = self.base / "run"
        self.config = self.base / "ports.json"
        self.write_config({"fs": 58096, "bsocr": 58028, "tableocr": 56010})

    def write_config(self, data):
        self.config.write_text(json.dumps(data), encoding="utf-8")

    def generate(self, port=None, config=None, out=None, container="svc-a", service=None):
        with contextlib.redirect_stdout(io.StringIO()):
            prepare(self.template, out or self.out, container, 1, 2,
                    monitor_mode="direct", port=port, ports_config=config or self.config,
                    service=service)
        return ET.parse(str((out or self.out) / "plan.jmx")).getroot()

    def enabled_ports(self, root):
        return [int(s.find('stringProp[@name="' + PORT_PROP + '"]').text)
                for s in root.iter("HTTPSamplerProxy")
                if s.get("enabled", "true").lower() != "false"]

    def disabled_ports(self, root):
        return [int(s.find('stringProp[@name="' + PORT_PROP + '"]').text)
                for s in root.iter("HTTPSamplerProxy")
                if s.get("enabled", "true").lower() == "false"]

    def test_explicit_port_rewrites_enabled_samplers_only(self):
        before = self.template.read_bytes()
        root = self.generate(port=9091)
        self.assertEqual(self.enabled_ports(root), [9091])
        self.assertEqual(self.disabled_ports(root), [TEMPLATE_PORT],
                         "a disabled sampler must not be touched")
        self.assertEqual(self.template.read_bytes(), before, "the template must never be rewritten")

    def test_service_selects_the_port_for_any_container_name(self):
        for index, container in enumerate(("table_v3", "ai-bsocr-serving-7d8f9", "anything")):
            with self.subTest(container=container):
                root = self.generate(container=container, service="tableocr",
                                     out=self.base / ("run-s-" + str(index)))
                self.assertEqual(self.enabled_ports(root), [56010])

    def test_no_service_leaves_the_jmx_port_untouched(self):
        # Library callers that do not care about ports keep the template value;
        # the runner still refuses to start without --service.
        root = self.generate(service=None)
        self.assertEqual(self.enabled_ports(root), [TEMPLATE_PORT])

    def test_unknown_service_is_an_error_not_a_fallback(self):
        with self.assertRaisesRegex(ValueError, "没有服务名"):
            self.generate(service="nosuch")

    def test_service_glob_selects_the_only_match(self):
        root = self.generate(service="tab*", out=self.base / "run-glob")
        self.assertEqual(self.enabled_ports(root), [56010])

    def test_service_glob_with_several_matches_is_rejected(self):
        # 命中多个就拒绝：宁可报错也不替用户挑一个端口
        self.write_config({"fs": 58096, "fs2": 58097})
        with self.assertRaisesRegex(ValueError, "有歧义"):
            self.generate(service="fs*")

    def test_service_glob_without_a_match_lists_the_available_names(self):
        with self.assertRaisesRegex(ValueError, "可用: .*bsocr.*fs.*tableocr"):
            self.generate(service="zz*")

    def test_image_name_normalizes_to_the_service_key(self):
        images = ("ai-tableocr-serving", "ai-tableocr-serving-rs",
                  "repo.hexops.cn/ai-app-docker/ai-tableocr-serving:1.0.7.rc.11-py311-x86_64")
        for index, service in enumerate(images):
            with self.subTest(service=service):
                root = self.generate(service=service, out=self.base / ("run-img-" + str(index)))
                self.assertEqual(self.enabled_ports(root), [56010])

    def test_rust_variant_image_reference_selects_the_port(self):
        # 现场实况：容器 fs_3.0.0 跑 ai-fs-serving-rs，手里只有镜像名时也能压
        self.write_config({"fs": 58096})
        root = self.generate(
            service="repo.hexops.cn/ai-app-docker/ai-fs-serving-rs:3.0.0-cu124-sm80-amd64-alpha.16",
            out=self.base / "run-rs")
        self.assertEqual(self.enabled_ports(root), [58096])

    def test_unknown_image_name_is_still_an_error(self):
        with self.assertRaisesRegex(ValueError, "没有服务名"):
            self.generate(service="ai-nosuch-serving-rs")

    def test_normalized_segment_beats_the_token_fallback(self):
        # ai-fs-serving-rs 同时含 fs 与 rs 两段：ai-<服务名>-serving 那一层优先，
        # 不会被分词兜底拖成歧义
        self.write_config({"fs": 58096, "rs": 61000})
        self.assertEqual(resolve_service_name("ai-fs-serving-rs",
                                              {"fs": 58096, "rs": 61000}), "fs")

    def test_exact_key_beats_the_normalized_service(self):
        # ports.json 里真有一个叫 ai-fs-serving 的 key 时，精确名优先，不能被归一化抢走
        config = {"ai-fs-serving": 11111, "fs": 58096}
        self.assertEqual(resolve_service_name("ai-fs-serving", config), "ai-fs-serving")

    def test_generic_words_in_ports_json_do_not_break_image_names(self):
        # 将来 ports.json 出现 ai / serving 这类词元，镜像名也不该变歧义
        config = {"ai": 1, "serving": 2, "fs": 58096, "rs": 3}
        self.assertEqual(resolve_service_name("ai-fs-serving-rs", config), "fs")

    def test_tokens_only_ambiguity_is_still_rejected(self):
        # 没有归一化层可依靠、分词又命中两个 key 时，仍然拒绝
        config = {"alpha": 1, "beta": 2}
        with self.assertRaisesRegex(ValueError, "有歧义"):
            resolve_service_name("ai-alpha-beta-x", config)

    def test_empty_ports_config_still_says_no_service(self):
        with self.assertRaisesRegex(ValueError, "没有服务名"):
            resolve_service_name("fs", {})

    def test_explicit_port_wins_over_the_service_lookup(self):
        root = self.generate(port=7003, service="bsocr", out=self.base / "run-p")
        self.assertEqual(self.enabled_ports(root), [7003])

    def test_missing_ports_config_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "端口配置不存在"):
            self.generate(config=self.base / "absent.json", service="fs")

    def test_invalid_ports_in_the_config_are_rejected(self):
        for value in (0, 65536, -1, "abc", ""):
            with self.subTest(value=value):
                self.write_config({"fs": value})
                with self.assertRaisesRegex(ValueError, "端口"):
                    self.generate(service="fs")

    def test_cli_rejects_invalid_port_and_missing_service(self):
        command = [sys.executable, "-B", str(ROOT / "prepare_run.py"),
                   "--template", str(self.template), "--run-dir", str(self.out),
                   "--container", "svc-a", "--threads", "1", "--duration", "2",
                   "--ports-config", str(self.config)]
        bad_port = subprocess.run(command + ["--port", "0"], text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.assertNotEqual(bad_port.returncode, 0)
        self.assertIn("端口", bad_port.stderr)
        no_service = subprocess.run(command, text=True, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=20)
        self.assertNotEqual(no_service.returncode, 0)
        self.assertIn("--service", no_service.stderr)
        self.assertFalse((self.out / "plan.jmx").exists())

    def test_runner_requires_service_before_creating_output(self):
        output = self.base / "results"
        result = subprocess.run(["bash", str(ROOT / "run_test.sh"), str(self.template),
                                 str(output), "svc-a", "1", "2"],
                                text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--service 必传", result.stdout)
        self.assertFalse(output.exists(), "a rejected run must not create the result tree")

    def test_runner_accepts_glob_and_image_names(self):
        # 校验放行：走到「JMX 文件不存在」而不是「服务名格式错误」
        for index, service in enumerate (("fs*", "ai-fs-serving-rs",
                                          "repo.hexops.cn/x/ai-fs-serving-rs:3.0.0")):
            with self.subTest(service=service):
                output = self.base / ("results-name-" + str(index))
                result = subprocess.run(
                    ["bash", str(ROOT / "run_test.sh"), str(self.base / "absent.jmx"),
                     str(output), "fs_3.0.0", "1", "2", "--service", service],
                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("服务名格式错误", result.stdout)
                self.assertIn("JMX文件不存在", result.stdout)
                self.assertFalse(output.exists())

    def test_runner_still_rejects_obviously_bad_service_names(self):
        for service in ("bad name", "a;b", "fs|rm"):
            with self.subTest(service=service):
                result = subprocess.run(
                    ["bash", str(ROOT / "run_test.sh"), str(self.template),
                     str(self.base / "results-bad"), "svc-a", "1", "2",
                     "--service", service],
                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("服务名格式错误", result.stdout)

    def test_runner_rejects_a_bad_port_before_creating_output(self):
        output = self.base / "results-port"
        result = subprocess.run(["bash", str(ROOT / "run_test.sh"), str(self.template),
                                 str(output), "svc-a", "1", "2", "--service", "fs",
                                 "--port", "0"],
                                text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("端口必须是", result.stdout)
        self.assertFalse(output.exists())


class ServiceNameResolutionTests(unittest.TestCase):
    """服务名归一化 + 容器内目录推导的纯函数契约（不碰 docker、不压测）。"""

    CONFIG = {"fs": 58096, "bsocr": 58028, "tableocr": 56010}

    def test_candidates_put_the_exact_name_and_the_image_service_first(self):
        self.assertEqual(service_name_candidates("ai-fs-serving-rs")[:2],
                         ["ai-fs-serving-rs", "fs"])
        # 完整镜像地址：原值 → 去掉 registry/tag 的镜像名 → 服务名
        self.assertEqual(service_name_candidates("repo.hexops.cn/x/ai-fs-serving-rs:3.0")[:3],
                         ["repo.hexops.cn/x/ai-fs-serving-rs:3.0", "ai-fs-serving-rs", "fs"])

    def test_registry_tag_and_digest_are_stripped(self):
        for raw in ("registry.example.com/team/ai-fs-serving-rs:3.0.0-cu124",
                    "ai-fs-serving-rs@sha256:" + "0" * 64,
                    "ai-fs-serving-rs"):
            with self.subTest(raw=raw):
                self.assertEqual(resolve_service_name(raw, self.CONFIG), "fs")

    def test_exact_key_and_glob_are_unchanged(self):
        self.assertEqual(resolve_service_name("bsocr", self.CONFIG), "bsocr")
        self.assertEqual(resolve_service_name("bs*", self.CONFIG), "bsocr")

    def test_image_name_is_its_own_container_dir(self):
        self.assertEqual(container_service_dir("ai-fs-serving-rs"), "ai-fs-serving-rs")
        self.assertEqual(default_target_path("ai-fs-serving-rs"),
                         "/hexapp/ai-fs-serving-rs/conf/server_config.json")

    def test_plain_name_keeps_the_serving_convention(self):
        self.assertEqual(default_target_path("fs"),
                         "/hexapp/ai-fs-serving/conf/server_config.json")

    def test_glob_needs_the_resolved_key_for_the_directory(self):
        self.assertEqual(default_target_path("fs*", "fs"),
                         "/hexapp/ai-fs-serving/conf/server_config.json")
        with self.assertRaisesRegex(ValueError, "--config-target-path"):
            default_target_path("fs*")

    def test_directory_derivation_never_escapes_hexapp(self):
        # resolved 来自 ports.json（本地文件），仍然不允许它把路径带出 /hexapp
        for name in ("../x", "a/b", "..", "."):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "--config-target-path"):
                    container_service_dir("svc", resolved=name)

    def test_image_shaped_but_nonconforming_names_are_rejected(self):
        # ai-serving（缺服务名）/ hex-layout-serving（不是 ai- 前缀）不再拼出假目录
        for name in ("ai-serving", "hex-layout-serving", "ai--serving"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "--config-target-path"):
                    container_service_dir(name)

    def test_registry_tag_does_not_leak_into_the_directory(self):
        self.assertEqual(default_target_path("repo.hexops.cn/x/ai-fs-serving-rs:3.0.0"),
                         "/hexapp/ai-fs-serving-rs/conf/server_config.json")


if __name__ == "__main__":
    unittest.main()
