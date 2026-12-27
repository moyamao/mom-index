import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from local_llm_runtime import LocalLlmRuntime, configured_lora_path, local_llm_for_analysis


class LocalLlmRuntimeTest(unittest.TestCase):
    @patch("local_llm_runtime.ini_get", return_value="missing/author-r2.gguf")
    def test_missing_lora_cannot_fall_back_to_the_base_model(self, _):
        with self.assertRaisesRegex(RuntimeError, "微调权重不存在"):
            configured_lora_path()

    @patch("local_llm_runtime.HTTPConnection")
    @patch("local_llm_runtime.subprocess.Popen")
    def test_reuse_rejects_wrong_or_missing_lora_without_stopping_the_service(self, popen, http):
        response = http.return_value.getresponse.return_value
        response.status = 200
        runtime = LocalLlmRuntime()
        runtime.enabled = True
        adapter = Path("/models/author-r2.gguf")
        with patch("local_llm_runtime.configured_lora_path", return_value=adapter), \
             patch("local_llm_runtime.Path.is_file", return_value=True), \
             patch("local_llm_runtime.ini_get_bool", return_value=True), \
             patch.object(runtime, "_require_free_port", side_effect=RuntimeError("occupied")), \
             patch.object(runtime, "_wait_ready", return_value="base.gguf"):
            for entries in ([], [{"path": "/models/other.gguf", "scale": 1}],
                            [{"path": str(adapter), "scale": 0}]):
                with self.subTest(entries=entries), patch("local_llm_runtime.json.load", return_value=entries):
                    with self.assertRaisesRegex(RuntimeError, "未加载指定"):
                        with runtime:
                            self.fail("wrong adapter")
                    self.assertIsNone(runtime._owner_lock)
        popen.assert_not_called()
        http.return_value.request.assert_called_with("GET", "/lora-adapters")

    @patch("local_llm_runtime.HTTPConnection")
    @patch("local_llm_runtime.subprocess.Popen")
    def test_owned_server_loads_and_verifies_adapter(self, popen, http):
        adapter = Path("/models/author-r2.gguf")
        http.return_value.getresponse.return_value.status = 200
        runtime = local_llm_for_analysis()
        runtime.enabled = True
        with patch.dict(os.environ), patch("local_llm_runtime.configured_lora_path", return_value=adapter) as locate, \
             patch("local_llm_runtime._verify_r2_weights") as verify, \
             patch("local_llm_runtime.json.load", return_value=[{"path": str(adapter), "scale": 1}]), \
             patch("local_llm_runtime.Path.is_file", return_value=True), \
             patch("local_llm_runtime.shutil.which", return_value="llama-server"), \
             patch.object(runtime, "_require_free_port"), patch.object(runtime, "_stop_owned"), \
             patch.object(runtime, "_wait_ready", return_value="base.gguf"):
            with runtime:
                cmd = popen.call_args.args[0]
                locate.assert_called_once_with(require_r2=True)
                verify.assert_called_once()
                self.assertEqual(cmd[cmd.index("--lora") + 1], str(adapter))
                http.return_value.request.assert_called_once_with("GET", "/lora-adapters")
                self.assertEqual(os.environ["MOM_INDEX_LLM_MODEL"], "base.gguf")

    @patch("local_llm_runtime.ini_get_bool", return_value=False)
    def test_disabled_runtime_does_nothing(self, _):
        runtime = LocalLlmRuntime()
        with runtime:
            self.assertIsNone(runtime.process)

    @patch("local_llm_runtime.os.killpg")
    @patch("local_llm_runtime.subprocess.Popen")
    @patch("local_llm_runtime.shutil.which", return_value="/opt/homebrew/bin/llama-server")
    @patch("local_llm_runtime.Path.is_file", return_value=True)
    @patch("local_llm_runtime.LocalLlmRuntime._require_free_port")
    @patch("local_llm_runtime.LocalLlmRuntime._wait_ready", side_effect=RuntimeError("not ready"))
    @patch("local_llm_runtime.ini_get_int", side_effect=lambda section, key, default: default)
    @patch("local_llm_runtime.ini_get", side_effect=lambda section, key, default="": default)
    @patch("local_llm_runtime.ini_get_bool", return_value=True)
    def test_startup_failure_stops_owned_server(
        self, _, __, ___, wait_ready, require_port, is_file, which, popen, killpg
    ):
        process = Mock(pid=1234)
        process.poll.return_value = None
        popen.return_value = process

        runtime = LocalLlmRuntime()
        with self.assertRaisesRegex(RuntimeError, "not ready"):
            runtime.__enter__()

        killpg.assert_called_once_with(1234, unittest.mock.ANY)
        process.wait.assert_called_once()
        self.assertIsNone(runtime._owner_lock)

    def test_no_proxy_adds_local_addresses_once(self):
        with patch.dict(os.environ, {"NO_PROXY": "example.com,127.0.0.1"}, clear=False):
            value = LocalLlmRuntime._no_proxy().split(",")
        self.assertEqual(value.count("127.0.0.1"), 1)
        self.assertEqual(value.count("localhost"), 1)

    @patch("local_llm_runtime.os.killpg")
    @patch("local_llm_runtime.subprocess.Popen")
    @patch("local_llm_runtime.shutil.which", return_value=None)
    @patch("local_llm_runtime.Path.is_file", return_value=True)
    @patch("local_llm_runtime.LocalLlmRuntime._require_free_port", side_effect=RuntimeError("occupied"))
    @patch("local_llm_runtime.LocalLlmRuntime._wait_ready", return_value="model.gguf")
    @patch("local_llm_runtime.ini_get_bool", return_value=True)
    def test_reused_server_is_not_started_or_stopped(self, enabled, ready, port, isfile, which, popen, killpg):
        with patch.dict(os.environ, {}, clear=False):
            with LocalLlmRuntime() as runtime:
                self.assertTrue(runtime.reused)
                self.assertIsNone(runtime.process)
                self.assertIsNone(runtime._owner_lock)
                self.assertEqual(os.environ["MOM_INDEX_LLM_MODEL"], "model.gguf")
            popen.assert_not_called()
            killpg.assert_not_called()
            which.assert_not_called()

    def test_owned_runtime_lock_blocks_other_jobs_until_released(self):
        first, second = LocalLlmRuntime(), LocalLlmRuntime()
        first._acquire_ownership_lock(65432)
        try:
            with self.assertRaisesRegex(RuntimeError, "按需模型任务正在运行"):
                second._acquire_ownership_lock(65432)
            self.assertIsNone(second._owner_lock)
        finally:
            first._release_ownership_lock()
        try:
            second._acquire_ownership_lock(65432)
            self.assertIsNotNone(second._owner_lock)
        finally:
            second._release_ownership_lock()

    @patch("local_llm_runtime.LocalLlmRuntime._stop_owned")
    def test_owned_runtime_exit_releases_lock(self, stop):
        runtime = LocalLlmRuntime()
        runtime.enabled = True
        runtime._acquire_ownership_lock(65432)
        runtime.__exit__(None, None, None)
        self.assertIsNone(runtime._owner_lock)
        stop.assert_called_once()

    @patch("local_llm_runtime.os.killpg")
    @patch("local_llm_runtime.subprocess.Popen")
    @patch("local_llm_runtime.shutil.which", return_value="/opt/homebrew/bin/llama-server")
    @patch("local_llm_runtime.Path.is_file", return_value=True)
    @patch("local_llm_runtime.LocalLlmRuntime._require_free_port", side_effect=RuntimeError("occupied"))
    @patch("local_llm_runtime.LocalLlmRuntime._wait_ready", side_effect=RuntimeError("模型身份不匹配"))
    @patch("local_llm_runtime.ini_get_bool", return_value=True)
    def test_mismatched_server_is_left_untouched(self, enabled, ready, port, isfile, which, popen, killpg):
        with self.assertRaisesRegex(RuntimeError, "身份不匹配"):
            with LocalLlmRuntime():
                self.fail("should never enter")
        popen.assert_not_called()
        killpg.assert_not_called()

    @patch("local_llm_runtime.json.load", return_value={"data": [{"id": "wrong.gguf"}]})
    @patch("local_llm_runtime.urllib.request.build_opener")
    def test_wait_ready_validates_identity_without_owned_process(self, opener, load):
        from unittest.mock import MagicMock
        opener.return_value.open.return_value = MagicMock()
        runtime = LocalLlmRuntime()
        with self.assertRaisesRegex(RuntimeError, "模型身份不匹配"):
            runtime._wait_ready(8080, Path("/models/expected.gguf"), 1)

    def test_reuse_can_be_disabled(self):
        with patch("local_llm_runtime.ini_get_bool", side_effect=lambda section, key, default: key == "enabled"), \
                patch("local_llm_runtime.Path.is_file", return_value=True), \
                patch("local_llm_runtime.shutil.which", return_value="/bin/llama-server"), \
                patch("local_llm_runtime.LocalLlmRuntime._require_free_port", side_effect=RuntimeError("occupied")), \
                patch("local_llm_runtime.LocalLlmRuntime._wait_ready") as ready:
            with self.assertRaisesRegex(RuntimeError, "occupied"):
                with LocalLlmRuntime():
                    self.fail("should never enter")
            ready.assert_not_called()


if __name__ == "__main__":
    unittest.main()
