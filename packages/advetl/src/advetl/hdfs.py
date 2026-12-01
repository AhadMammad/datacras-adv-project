"""The lake's file system: a thin, result-checking wrapper over fsspec's WebHDFS client."""
from __future__ import annotations

import shutil
from pathlib import Path

import requests
from fsspec.implementations.webhdfs import WebHDFS

UPLOAD_BLOCK = 64 << 20


class LakeError(RuntimeError):
    pass


class Lake:
    def __init__(self, host: str, port: int, user: str, hdfs_uri: str, data_proxy: dict[str, str] | None = None) -> None:
        self.http = f"http://{host}:{port}"
        self.hdfs_uri = hdfs_uri.rstrip("/")
        self.fs = WebHDFS(host, port=port, user=user, data_proxy=data_proxy or None)

    def uri(self, path: str) -> str:
        """Fully qualified location, as stored in the metastore."""
        return self.hdfs_uri + path

    # fsspec ignores the {"boolean": ...} result of MKDIRS and DELETE; check it here.
    def _bool(self, op: str, method: str, path: str, **kw) -> bool:
        return bool(self.fs._call(op, method=method, path=path, **kw).json().get("boolean"))

    def mkdirs(self, path: str) -> None:
        if not self._bool("MKDIRS", "put", path):
            raise LakeError(f"MKDIRS {path} failed")

    def delete(self, path: str, recursive: bool = True) -> None:
        if self.exists(path) and not self._bool("DELETE", "delete", path, recursive=str(recursive).lower()):
            raise LakeError(f"DELETE {path} failed")

    def rename(self, src: str, dst: str) -> None:
        """Atomic directory rename. HDFS would move src *into* an existing dst, so dst must not exist."""
        if self.exists(dst):
            raise LakeError(f"RENAME target {dst} already exists")
        if not self._bool("RENAME", "put", src, destination=dst):
            raise LakeError(f"RENAME {src} -> {dst} failed")

    def exists(self, path: str) -> bool:
        return self.fs.exists(path)

    def ls(self, path: str) -> list[str]:
        return [p["name"] for p in self.fs.ls(path, detail=True)] if self.exists(path) else []

    def put(self, local: Path, remote: str) -> None:
        with open(local, "rb") as src, self.fs.open(remote, "wb", block_size=UPLOAD_BLOCK) as dst:
            shutil.copyfileobj(src, dst, 8 << 20)

    def writable(self) -> tuple[bool, str]:
        """Namenode out of safe mode with a live datanode, and the root listable."""
        try:
            jmx = requests.get(f"{self.http}/jmx", params={"qry": "Hadoop:service=NameNode,name=NameNodeInfo"},
                               timeout=10).json()["beans"][0]
            if jmx.get("Safemode"):
                return False, f"namenode in safe mode: {jmx['Safemode']}"
            if jmx.get("LiveNodes", "{}") == "{}":
                return False, "no live datanode"
            self.fs.ls("/")
            return True, "ok"
        except Exception as e:  # noqa: BLE001 - reported to the user
            return False, f"{type(e).__name__}: {e}"
