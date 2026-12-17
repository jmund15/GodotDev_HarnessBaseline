#!/usr/bin/env python3
"""Proof for user_scope/hooks/ollama_healthcheck.py: a healthy probe is silent; a dead alias, an
unreachable Ollama and an unreadable registry each print a line. The hook runs as a subprocess
against a planted home (models.yaml) and a local stand-in for Ollama's /api/tags.

    python3 .claude/tests/test_ollama_healthcheck.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HOOK = Path(sys.argv[1]) if len(sys.argv) > 1 else (
    Path(__file__).resolve().parents[1] / "user_scope" / "hooks" / "ollama_healthcheck.py")
YAML = "aliases:\n  qwen-local: ollama_chat/qwen3:8b\n  gemma-local: ollama_chat/gemma3:4b\ndefaults:\n  reader: qwen-local\n"
LLAMA_READER_YAML = ("aliases:\n  qwen-local: ollama_chat/qwen3:8b\n  inkling-local: llama_server/inkling-2-mini-ud-q3_k_xl\n"
                     "defaults:\n  reader: inkling-local\nbackends:\n  llama_server:\n    exe: {exe}\n"
                     "    models:\n      inkling-2-mini-ud-q3_k_xl:\n        gguf: {gguf}\n        port: 8091\n")
LLAMA_DEAD_YAML = ("aliases:\n  qwen-local: ollama_chat/qwen3:8b\n  inkling-local: llama_server/inkling-2-mini\n"
                   "  spare-local: llama_server/spare\ndefaults:\n  reader: qwen-local\nbackends:\n  llama_server:\n"
                   "    exe: {exe}\n    models:\n      inkling-2-mini:\n        gguf: {gguf}\n"
                   "        port: 8091\n      spare:\n        port: 8092\n        gguf: \"{spare}\"\n")


def serve(installed):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"models": [{"name": n} for n in installed]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run_hook(home, base):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_")}
    env.update(HOME=str(home), USERPROFILE=str(home), OLLAMA_API_BASE=base,
               WORKSTATION_PROFILE_PATH=str(home / "no_profile.json"))
    done = subprocess.run([sys.executable, str(HOOK)], input="{}", capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=30)
    return done.returncode, done.stdout


def main():
    failures = []

    def check(label, cond, detail=""):
        print("%-4s %s" % ("ok" if cond else "FAIL", label))
        if not cond:
            failures.append(label + (": " + str(detail)[:200] if detail else ""))

    with tempfile.TemporaryDirectory(prefix="ollama_hc_") as tmp:
        home = Path(tmp)
        (home / ".config" / "ai-worker").mkdir(parents=True)
        yaml_path = home / ".config" / "ai-worker" / "models.yaml"

        server = serve(["qwen3:8b", "gemma3:4b"])
        base = "http://127.0.0.1:%d" % server.server_port
        yaml_path.write_text(YAML, encoding="utf-8")
        rc, out = run_hook(home, base)
        check("every alias resolves: exit 0 and nothing printed", rc == 0 and out == "", (rc, out))
        server.shutdown()

        server = serve(["qwen3:8b"])
        rc, out = run_hook(home, "http://127.0.0.1:%d" % server.server_port)
        check("a dead alias is named", rc == 0 and "gemma-local" in out and "DEAD" in out, (rc, out))
        server.shutdown()

        server = serve(["qwen3:8b"])
        yaml_path.unlink()
        rc, out = run_hook(home, "http://127.0.0.1:%d" % server.server_port)
        check("an unreadable registry says alias resolution is unchecked", rc == 0 and "UNCHECKED" in out, (rc, out))
        server.shutdown()

        probe = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        port = probe.server_port
        probe.server_close()
        rc, out = run_hook(home, "http://127.0.0.1:%d" % port)
        check("an unreachable Ollama prints the serve step", rc == 0 and "ollama serve" in out, (rc, out))

        gguf = home / "inkling.gguf"
        gguf.write_bytes(b"")
        exe = home / "llama-server.exe"
        exe.write_bytes(b"")
        yaml_path.write_text(LLAMA_READER_YAML.format(exe=exe.as_posix(), gguf=gguf.as_posix()), encoding="utf-8")
        rc, out = run_hook(home, "http://127.0.0.1:%d" % port)
        check("a llama_server reader with Ollama unreachable prints nothing", rc == 0 and out == "", (rc, out))

        spare = home / "spare.gguf"
        spare.write_bytes(b"")
        yaml_path.write_text(LLAMA_DEAD_YAML.format(exe=exe.as_posix(), gguf=(home / "missing.gguf").as_posix(),
                                                    spare=spare.as_posix()), encoding="utf-8")
        server = serve(["qwen3:8b"])
        rc, out = run_hook(home, "http://127.0.0.1:%d" % server.server_port)
        check("a llama_server alias whose gguf is missing is named; a present one is not, even listed after "
              "another key and quoted",
              rc == 0 and "inkling-local" in out and "spare-local" not in out, (rc, out))
        server.shutdown()

        yaml_path.write_text(LLAMA_READER_YAML.format(exe=exe.as_posix(), gguf=(home / "missing.gguf").as_posix()), encoding="utf-8")
        rc, out = run_hook(home, "http://127.0.0.1:%d" % port)
        check("a llama_server reader whose gguf is missing is named while Ollama is unreachable",
              rc == 0 and "inkling-local" in out, (rc, out))

        yaml_path.write_text(LLAMA_DEAD_YAML.format(exe=(home / "no-such.exe").as_posix(), gguf=gguf.as_posix(),
                                                    spare=spare.as_posix()), encoding="utf-8")
        server = serve(["qwen3:8b"])
        rc, out = run_hook(home, "http://127.0.0.1:%d" % server.server_port)
        check("a missing llama-server exe marks every llama_server alias dead",
              rc == 0 and "inkling-local" in out and "spare-local" in out, (rc, out))
        server.shutdown()

    if failures:
        print("\nFAILED:\n  " + "\n  ".join(failures))
        sys.exit(1)
    print("all ok")


if __name__ == "__main__":
    main()
