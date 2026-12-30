import asyncio
import json
import os
from contextlib import contextmanager
from pathlib import Path


class LspError(RuntimeError):
    pass


class Client:
    def __init__(self, runner: asyncio.Runner, process: asyncio.subprocess.Process):
        self.runner = runner
        self.process = process
        self.sequence = 0

    def send(self, **message) -> None:
        data = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode()
        header = f"Content-Length: {len(data)}\r\n\r\n".encode()
        self.process.stdin.write(header + data)

    async def response(self) -> dict:
        await self.process.stdin.drain()
        stream = self.process.stdout
        while True:
            header = await stream.readuntil(b"\r\n\r\n")
            fields = dict(line.split(b":", 1) for line in header.lower().splitlines() if line)
            if b"content-length" not in fields:
                raise LspError("Missing Content-Length in language server response")
            message = json.loads(await stream.readexactly(int(fields[b"content-length"])))
            if "method" in message:
                if "id" in message:
                    self.send(
                        id=message["id"],
                        error={"code": -32601, "message": "Unsupported method"},
                    )
                continue
            if message.get("id") != self.sequence:
                raise LspError("Unexpected language server response ID")
            return message

    def request(self, method: str, params: dict | None = None):
        self.sequence += 1
        self.send(id=self.sequence, method=method, params=params)
        try:
            reply = self.runner.run(asyncio.wait_for(self.response(), timeout=10))
        except TimeoutError as error:
            raise LspError(f"Language server timed out during {method}") from error
        except asyncio.IncompleteReadError as error:
            raise LspError(f"Language server exited during {method}") from error
        if "error" in reply:
            raise LspError(f"{method}: {reply['error']['message']}")
        return reply["result"]

    def initialize(self, root: Path) -> None:
        result = self.request(
            "initialize",
            {
                "processId": os.getpid(),
                "rootUri": root.as_uri(),
                "workspaceFolders": [{"name": root.name, "uri": root.as_uri()}],
                "capabilities": {
                    "general": {"positionEncodings": ["utf-8"]},
                    "textDocument": {"hover": {"contentFormat": ["plaintext"]}},
                },
            },
        )
        if result["capabilities"].get("positionEncoding") != "utf-8":
            raise LspError("Python AST positions require an LSP server supporting UTF-8")
        self.send(method="initialized", params={})


@contextmanager
def session(root: Path, *command: str):
    with asyncio.Runner() as runner:
        process = runner.run(
            asyncio.create_subprocess_exec(
                *command,
                cwd=root,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
        )
        client = Client(runner, process)
        try:
            client.initialize(root)
            yield client
            client.request("shutdown")
            client.send(method="exit", params=None)
            process.stdin.close()
            runner.run(asyncio.wait_for(process.wait(), timeout=3))
        finally:
            if process.returncode is None:
                process.kill()
                runner.run(process.wait())
