"""No model, production connection, socket, or training artifacts are needed."""
import json
import signal
import subprocess
import unittest
from unittest.mock import Mock, call, patch

from analyzer import forward_r2 as r2


def item(text="我很担心。", platform="xueqiu"):
    row = dict(platform=platform, sector="storage", analysis_text=text)
    return dict(row, id=r2.input_id(**row))


def completion(owner="author", emotion="negative", finish="stop"):
    return {"model": str(r2.BASE), "choices": [{
        "finish_reason": finish, "message": {
            "content": json.dumps(dict(owner=owner, emotion=emotion))}}]}


class ForwardReplayTests(unittest.TestCase):
    def setUp(self):
        def stub(target):
            p = patch.object(*target)
            self.addCleanup(p.stop)
            return p.start()

        self.sock = stub((r2.socket, "socket")).return_value.__enter__.return_value
        self.verify = stub((r2, "_verify_files"))
        self.launch = stub((r2.subprocess, "Popen"))
        self.proc = self.launch.return_value
        self.proc.poll.return_value = None
        self.sleep = stub((r2.time, "sleep"))
        self.api = stub((r2, "_api"))
        self.chat = Mock(return_value=completion())
        self.models = {"data": [{"id": str(r2.BASE)}]}
        self.adapters = [{"path": str(r2.ADAPTER), "scale": 1}]

        def respond(path, payload=None, timeout=None):
            if path == "/v1/chat/completions":
                return self.chat(payload)
            return {"/health": {"status": "ok"}, "/v1/models": self.models,
                    "/lora-adapters": self.adapters}[path]

        self.api.side_effect = respond

    def test_empty_private_or_stale_id_never_launches(self):
        self.assertEqual(list(r2.predict([])), [])
        for bad in (item(platform="wechat"), item(" "), dict(item(), sector="gold")):
            with self.assertRaises(ValueError):
                list(r2.predict([item(), bad]))
        self.launch.assert_not_called()
        self.verify.assert_not_called()
        self.api.assert_not_called()

    def test_occupied_port_is_not_reused_or_killed(self):
        self.sock.bind.side_effect = OSError("busy")
        with self.assertRaises(OSError):
            list(r2.predict([item()]))
        self.sock.bind.assert_called_once_with(("127.0.0.1", 19372))
        self.launch.assert_not_called()
        self.api.assert_not_called()
        self.proc.terminate.assert_not_called()

    def test_frozen_request_dedup_and_cleanup(self):
        previous = signal.getsignal(signal.SIGTERM)
        self.assertEqual(r2.SPEC_SHA256, "d4e446699857a01ac3d13475e399e818c5bfd9193b75a83e47cd606922a5d875")
        key = "3f4bfbe486297d016343cb307058685fdaf31926f2880e8b23593e67eb295e2a"
        row = dict(item(), id=key, author="不应发送")
        result = list(r2.predict([row, row]))
        self.assertEqual(result, [(key, dict(owner="author", emotion="negative"), [])])
        self.verify.assert_called_once_with()
        self.assertEqual(self.launch.call_args.args[0], [
            str(r2.SERVER), "-m", str(r2.BASE), "--host", "127.0.0.1", "--port", "19372",
            "-c", "32768", "-ngl", "99", "--parallel", "8", "--no-kv-unified",
            "-cb", "--cache-prompt", "--no-reasoning-preserve", "--lora",
            str(r2.ADAPTER), "--offline", "--log-disable"])
        self.chat.assert_called_once_with({
            "model": str(r2.BASE), **r2.GENERATION, "messages": [r2.SYSTEM, {
                "role": "user",
                "content": '{"platform":"xueqiu","sector":"storage","analysis_text":"我很担心。"}'}]})
        self.proc.terminate.assert_called_once_with()
        self.proc.wait.assert_called_once()
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_identity_failure_does_not_send_any_post(self):
        self.adapters[0]["scale"] = 0
        with self.assertRaises(RuntimeError):
            list(r2.predict([item()]))
        self.proc.terminate.assert_called_once_with()
        self.chat.assert_not_called()

    def test_mismatched_service_does_not_release_batch(self):
        def change(payload):
            self.models["data"][0]["id"] = "a-different-base"
            return completion()
        self.chat.side_effect = change
        with self.assertRaises(RuntimeError):
            next(r2.predict([item()]))
        self.proc.terminate.assert_called_once_with()

    def test_consistency_and_transport_retries_without_post_text(self):
        self.chat.side_effect = [OSError("不应写入正文"), completion(owner="market"), completion()]
        self.assertEqual(list(r2.predict([item()])), [
            (item()["id"], dict(owner="author", emotion="negative"), ["OSError", "owner/emotion"])])
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])

    def test_final_failure_retained(self):
        self.chat.side_effect = [completion(finish="length"), completion(emotion="skip"),
                                 completion(emotion="other")]
        self.assertEqual(list(r2.predict([item()])), [
            (item()["id"], None, ["incomplete", "owner/emotion", "enum"])])
        self.assertEqual(self.chat.call_count, 3)

    def test_generator_close_stops_owned_process_only(self):
        self.proc.wait.side_effect = [subprocess.TimeoutExpired("llama-server", 20), 0]
        gen = r2.predict([item(str(i)) for i in range(9)])
        self.assertEqual(next(gen)[0], item("0")["id"])
        gen.close()
        self.assertEqual(self.chat.call_count, 8)
        self.proc.kill.assert_called_once_with()


class TransportTest(unittest.TestCase):
    def test_redirect_rejected_on_loopback(self):
        with patch.object(r2, "HTTPConnection") as factory:
            conn = factory.return_value
            conn.getresponse.return_value.status = 302
            with self.assertRaises(r2.HTTPException):
                r2._api("/health")
            factory.assert_called_once_with("127.0.0.1", 19372, timeout=15)
            conn.request.assert_called_once()
            conn.close.assert_called_once()

    def test_bad_digest_stops_before_launch(self):
        with patch.object(r2.Path, "open", unittest.mock.mock_open(read_data=b"wrong")):
            with self.assertRaisesRegex(RuntimeError, "历史版本不一致"):
                r2._verify_files()


if __name__ == "__main__":
    unittest.main()
