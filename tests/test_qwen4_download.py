import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "download_qwen4", Path(__file__).parents[1] / "deploy/download_qwen4.py",
)
downloader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(downloader)


class DownloadTests(unittest.TestCase):
    revision = "a" * 40
    data = b"GGUF test fixture\x00\x01"

    def test_parallel_command_preserves_interface_and_partial_name(self):
        args = SimpleNamespace(connections=8, interface="test-wired")
        partial = Path("/tmp/model.gguf.part")
        command = downloader.download_command(args, partial, "https://example.org/model.gguf")
        self.assertEqual(command[0], "aria2c")
        for value in ("--interface=test-wired", "--split=8", "--max-connection-per-server=8",
                      "--out=model.gguf.part", "--continue=true", "--auto-file-renaming=false",
                      "--allow-overwrite=false", "--all-proxy=", "--check-certificate=true"):
            self.assertIn(value, command)

    def test_parallel_files_are_verified_before_promotion(self):
        def command(args):
            if args[0] == "curl":
                output = Path(args[args.index("--output") + 1])
                output.write_text(json.dumps(self.metadata()))
            else:
                self.assertEqual(args[0], "aria2c")
                directory = Path(next(value.split("=", 1)[1] for value in args if value.startswith("--dir=")))
                name = next(value.split("=", 1)[1] for value in args if value.startswith("--out="))
                (directory / name).write_bytes(self.data)
            return subprocess.CompletedProcess(args, 0)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            self.invoke(directory, command, ("--connections", "8"))
            for name in downloader.FILES:
                self.assertEqual((directory / name).read_bytes(), self.data)

    def test_sparse_parallel_partial_resumes_with_control_file(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            manifest = {"repo": downloader.REPO, "revision": self.revision, "files": [
                {"name": name, "size": len(self.data), "sha256": hashlib.sha256(self.data).hexdigest()}
                for name in downloader.FILES
            ]}
            (directory / "download-manifest.json").write_text(json.dumps(manifest))
            for name in downloader.FILES[1:]:
                (directory / name).write_bytes(self.data)
            partial = directory / (downloader.FILES[0] + ".part")
            partial.write_bytes(bytes(len(self.data)))
            control = partial.with_name(partial.name + ".aria2")
            control.touch()
            with self.assertRaisesRegex(SystemExit, "Parallel partial requires"):
                self.invoke(directory, lambda args: self.fail("must not start curl"))
            def command(args):
                self.assertEqual(args[0], "aria2c")
                partial.write_bytes(self.data)
                control.unlink()
                return subprocess.CompletedProcess(args, 0)
            self.invoke(directory, command, ("--connections", "8"))
            self.assertTrue((directory / downloader.FILES[0]).exists())

    def metadata(self):
        return {
            "sha": self.revision,
            "siblings": [{
                "rfilename": name,
                "lfs": {"sha256": hashlib.sha256(self.data).hexdigest(), "size": len(self.data)},
            } for name in downloader.FILES],
        }

    def invoke(self, directory, command, extra=()):
        with patch("sys.argv", [
            "download_qwen4.py", "--output", str(directory), "--interface", "test-wired", *extra,
        ]), patch.object(downloader.subprocess, "run", side_effect=command), patch.object(
            downloader.shutil, "which", return_value="/usr/bin/curl",
        ), patch.object(downloader.shutil, "disk_usage", return_value=SimpleNamespace(free=10**12)), contextlib.redirect_stdout(io.StringIO()):
            downloader.main()

    def test_mirror_fallback_pins_revision_and_binds_every_transfer(self):
        commands = []
        def command(args):
            commands.append(args)
            self.assertEqual(args[args.index("--interface") + 1], "test-wired")
            self.assertIn("--fail", args)
            if args[-1].startswith("https://huggingface.co/"):
                return subprocess.CompletedProcess(args, 28)
            output = Path(args[args.index("--output") + 1])
            if "/api/models/" in args[-1]:
                output.write_text(json.dumps(self.metadata()))
            else:
                self.assertIn("/resolve/" + self.revision + "/", args[-1])
                output.write_bytes(self.data)
            return subprocess.CompletedProcess(args, 0)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            self.invoke(directory, command)
            manifest = json.loads((directory / "download-manifest.json").read_text())
            self.assertEqual(manifest["revision"], self.revision)
            for name in downloader.FILES:
                self.assertEqual((directory / name).read_bytes(), self.data)
                self.assertFalse((directory / (name + ".part")).exists())
        self.assertEqual(len(commands), 2 + 2 * len(downloader.FILES))

    def test_corrupt_download_is_not_promoted(self):
        def command(args):
            output = Path(args[args.index("--output") + 1])
            if "/api/models/" in args[-1]:
                output.write_text(json.dumps(self.metadata()))
            else:
                output.write_bytes(b"corrupt")
            return subprocess.CompletedProcess(args, 0)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            with self.assertRaisesRegex(SystemExit, "failed SHA256"):
                self.invoke(directory, command)
            target = directory / downloader.FILES[0]
            self.assertFalse(target.exists())
            self.assertTrue(target.with_suffix(".gguf.part").exists())

    def test_complete_partial_and_existing_files_need_no_network(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            manifest = {"repo": downloader.REPO, "revision": self.revision, "files": [
                {"name": name, "size": len(self.data), "sha256": hashlib.sha256(self.data).hexdigest()}
                for name in downloader.FILES
            ]}
            (directory / "download-manifest.json").write_text(json.dumps(manifest))
            for i, name in enumerate(downloader.FILES):
                path = directory / (name + ".part" if i == 0 else name)
                path.write_bytes(self.data)
            def command(args):
                self.fail("verified files must not trigger network requests")
            self.invoke(directory, command)
            self.assertTrue((directory / downloader.FILES[0]).exists())


if __name__ == "__main__":
    unittest.main()
