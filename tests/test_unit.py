"""Offline unit tests for llmops (registry, host detection, GPU selection, CLI, runner)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmops import cli, host, registry, runner


class RegistryTests(unittest.TestCase):
    def test_load_repo_registry_has_unique_ports(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        models = registry.load(repo_root / "models.toml", include_local=False)
        self.assertGreaterEqual(len(models), 3)
        ports = [m.port for m in models.values()]
        self.assertEqual(len(ports), len(set(ports)), "Duplicate ports in models.toml")

    def test_local_overlay_merges_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "models.toml").write_text(
                """
[models."base-a"]
file = "a.gguf"
alias = "base-a"
port = 8080
min_vram_gb = 4
ctx_size = 8192
""",
                encoding="utf-8",
            )
            (root / "models.local.toml").write_text(
                """
[models."base-a"]
file = "a-custom.gguf"
alias = "base-a"
port = 8080
min_vram_gb = 6
ctx_size = 16384

[models."local-only"]
file = "local.gguf"
alias = "local-only"
port = 8099
min_vram_gb = 12
ctx_size = 32768
n_cpu_moe = 4
""",
                encoding="utf-8",
            )

            merged = registry.load(root / "models.toml")
            self.assertEqual(merged["base-a"].file, "a-custom.gguf")
            self.assertEqual(merged["base-a"].ctx_size, 16384)
            self.assertEqual(merged["local-only"].n_cpu_moe, 4)

            base_only = registry.load(root / "models.toml", include_local=False)
            self.assertEqual(list(base_only.keys()), ["base-a"])
            self.assertEqual(base_only["base-a"].file, "a.gguf")


class HostTests(unittest.TestCase):
    def test_load_defaults_when_no_host_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hosts").mkdir()
            with mock.patch.object(host, "hostname", return_value="testbox"), \
                 mock.patch.object(host, "detect_tailscale_ip", return_value="100.64.0.10"):
                h = host.load(root)
            self.assertEqual(h.hostname, "testbox")
            self.assertEqual(h.bind_ip, "100.64.0.10")
            self.assertIsNone(h.config_path)

    def test_load_falls_back_to_localhost_without_tailscale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hosts").mkdir()
            with mock.patch.object(host, "hostname", return_value="testbox"), \
                 mock.patch.object(host, "detect_tailscale_ip", return_value=None):
                h = host.load(root)
            self.assertEqual(h.bind_ip, "127.0.0.1")

    def test_detect_gpus_parses_nvidia_smi(self) -> None:
        sample = "0, NVIDIA GeForce RTX 3090, 24576, 22528\n1, NVIDIA RTX A4000, 16384, 8192\n"
        with mock.patch("subprocess.check_output", return_value=sample):
            gpus = host.detect_gpus()
        self.assertEqual(len(gpus), 2)
        self.assertEqual(gpus[0].index, 0)
        self.assertAlmostEqual(gpus[0].total_gib, 24.0)
        self.assertAlmostEqual(gpus[0].free_gib, 22.0)
        self.assertEqual(gpus[1].index, 1)


class CliSelectionTests(unittest.TestCase):
    def test_pick_gpu_chooses_most_free_vram(self) -> None:
        gpus = [
            host.GPU(index=0, name="GPU0", total_mib=24576, free_mib=10240),
            host.GPU(index=1, name="GPU1", total_mib=24576, free_mib=20480),
        ]
        self.assertEqual(cli._pick_gpu(gpus, need_gib=8.0), 1)
        self.assertEqual(cli._pick_gpu(gpus, need_gib=8.0, prefer_index=0), 0)
        self.assertIsNone(cli._pick_gpu(gpus, need_gib=15.0, prefer_index=0))
        self.assertIsNone(cli._pick_gpu(gpus, need_gib=30.0))


class RunnerTests(unittest.TestCase):
    def test_container_name_and_missing_gguf(self) -> None:
        m = registry.Model(
            name="demo-4b",
            file="missing.gguf",
            alias="demo-4b",
            port=8080,
            min_vram_gb=4.0,
            ctx_size=8192,
            kv_type="q8_0",
            description="demo",
        )
        self.assertEqual(runner.container_name(m, 0), "llmops-demo-4b-gpu0")
        with tempfile.TemporaryDirectory() as tmp:
            h = host.Host(
                hostname="box",
                gguf_dir=Path(tmp),
                bind_ip="127.0.0.1",
                autostart=None,
                image="ghcr.io/ggml-org/llama.cpp:server-cuda",
                config_path=None,
            )
            with self.assertRaises(FileNotFoundError):
                runner.start(m, h, gpu_index=0)

    def test_start_passes_moe_and_draft_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gguf_dir = Path(tmp)
            (gguf_dir / "target.gguf").write_bytes(b"")
            (gguf_dir / "draft.gguf").write_bytes(b"")
            target = registry.Model(
                name="moe-35b",
                file="target.gguf",
                alias="moe-35b",
                port=8083,
                min_vram_gb=21.0,
                ctx_size=65536,
                kv_type="q8_0",
                description="moe",
                n_cpu_moe=8,
                chat_template_kwargs='{"enable_thinking": false}',
            )
            draft = registry.Model(
                name="draft-0.8b",
                file="draft.gguf",
                alias="draft-0.8b",
                port=8079,
                min_vram_gb=1.5,
                ctx_size=32768,
                kv_type="q8_0",
                description="draft",
            )
            h = host.Host(
                hostname="box",
                gguf_dir=gguf_dir,
                bind_ip="100.64.0.10",
                autostart=None,
                image="ghcr.io/ggml-org/llama.cpp:server-cuda",
                config_path=None,
            )
            fake_inst = runner.RunningInstance(
                container="llmops-moe-35b-gpu0",
                model="moe-35b",
                gpu=0,
                port=8083,
                state="running",
                health="starting",
                draft="draft-0.8b",
            )
            captured_cmds: list[tuple[str, ...]] = []

            def fake_docker(*args: str, **kwargs):
                captured_cmds.append(args)
                return mock.Mock(stdout="", returncode=0)

            with mock.patch.object(runner, "find_instance", side_effect=[None, fake_inst]), \
                 mock.patch.object(runner, "_docker", side_effect=fake_docker):
                inst = runner.start(target, h, gpu_index=0, draft=draft, draft_max=12)

            self.assertEqual(inst.container, "llmops-moe-35b-gpu0")
            run_cmd = captured_cmds[-1]
            self.assertIn("--n-cpu-moe", run_cmd)
            self.assertIn("8", run_cmd)
            self.assertIn("--chat-template-kwargs", run_cmd)
            self.assertIn("--spec-draft-model", run_cmd)
            self.assertIn("/models/draft.gguf", run_cmd)
            self.assertIn("12", run_cmd)


if __name__ == "__main__":
    unittest.main()
