"""Package the frozen Apple Silicon inference runtime for an independent job."""
import hashlib
import os
from pathlib import Path
import platform
import subprocess

FOLDER = "runtime-r2"
# Digest of the ordered filenames and file hashes of the original 0.4.0 build.
# The server itself is also checked against the version recorded by the study.
RUNTIME_SHA = "ea3ef13cb228b1f10fffc7fc7a78154d3fb50edfd2ffc3032e5088a4d6a07e13"
SOURCES = {
    "llama.cpp": (
        "bin/llama-server", "lib/libllama-server-impl.dylib", "lib/libllama-common.0.dylib",
        "lib/libllama.0.dylib", "lib/libmtmd.0.dylib"),
    "ggml": (
        "lib/libggml.0.dylib", "lib/libggml-base.0.dylib", "libexec/libggml-blas.so",
        "libexec/libggml-metal.so", "libexec/libggml-cpu-apple_m1.so",
        "libexec/libggml-cpu-apple_m2_m3.so", "libexec/libggml-cpu-apple_m4.so"),
    "libomp": ("lib/libomp.dylib",),
    "openssl@3": ("lib/libssl.3.dylib", "lib/libcrypto.3.dylib"),
}
LICENSES = {"llama.cpp": "LICENSE", "ggml": "LICENSE", "libomp": "LICENSE.TXT",
            "openssl@3": "LICENSE.txt"}
FILES = {Path(p).name: Path("/opt/homebrew/opt") / pkg / p
         for pkg, paths in SOURCES.items() for p in paths}


def check(files):
    digest = hashlib.sha256()
    for name, path in sorted(files.items()):
        if not path.is_file():
            raise RuntimeError(f"前瞻运行环境缺少文件 {path}")
        digest.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    if digest.hexdigest() != RUNTIME_SHA:
        raise RuntimeError("前瞻推理程序或依赖校验失败，未修改系统安装")


def package(archive):
    check(FILES)
    for name, src in FILES.items():
        archive.write(src, FOLDER + "/" + name)
    for pkg, name in LICENSES.items():
        archive.write(Path("/opt/homebrew/opt") / pkg / name, f"licenses/{pkg}/{name}")


def verify(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise RuntimeError("独立运行目录不可用")
    if {p.name for p in directory.iterdir()} != set(FILES) or any(p.is_symlink() for p in directory.iterdir()):
        raise RuntimeError("独立运行目录清单不一致")
    check({name: directory / name for name in FILES})


def process_options(directory):
    # Set library lookup only for this subprocess. The production job keeps its own libraries.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "GGML_BACKEND_"))}
    env["DYLD_LIBRARY_PATH"] = str(directory)
    return dict(cwd=str(directory), env=env)


def prepare(directory):
    verify(directory)
    server = directory / "llama-server"
    server.chmod(0o700)  # zip extraction strips executable permissions
    options = process_options(directory)
    options["env"]["DYLD_PRINT_LIBRARIES"] = "1"
    result = subprocess.run([str(server), "--list-devices"], **options,
                            capture_output=True, text=True, timeout=90)
    if result.returncode:
        tail = [line for line in result.stderr.splitlines() if not line.startswith("dyld[")]
        raise RuntimeError(f"独立版启动失败，macOS {platform.mac_ver()[0]} {platform.machine()}，"
                           f"退出码 {result.returncode}，{str(tail[-3:])[:350]}")
    # Check the loaded libraries before transferring large weights or registering launchd.
    loaded = {line.split("> ", 1)[-1] for line in result.stderr.splitlines() if line.startswith("dyld[")}
    missing = [name for name in FILES if name.endswith(".dylib") and str(directory / name) not in loaded]
    if missing or not any(str(directory / n) in loaded for n in FILES if n.startswith("libggml-cpu-")):
        raise RuntimeError(f"无法确认独立版运行库或 CPU 后端加载情况 {missing}")

