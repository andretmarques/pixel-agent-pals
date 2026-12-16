"""Validate pinned release archives and their installed payloads."""
import hashlib
import json
import re
import tarfile
import unicodedata
from pathlib import PurePosixPath

require = r.require

UPGRADE_REVISIONS = (
    ("b98b20bf037607774d95cd2af4aa31d48f885b33", "dc310b7561ee1090afbbdd3f552f7f229c19532021a32133022c383be5781cfd"),
    ("f2fc1eb226836f0b0a8a01c7266418c9823e2182", "00fca2a91bfdfe242ec5e1b53272259ac8a70342c5ad1b76656fad59b5bb2155"),
)
MANIFESTS = {
    UPGRADE_REVISIONS[0][1]: "6952241d2558e53ed1c28f22775b8f8edbecb335997507502a9a4c6319bf2149",
    UPGRADE_REVISIONS[1][1]: "c8c32e3aab1f683fe09810d05683ed501c56a71de3cb740e07105b3bdfa2cd0e",
}
UPGRADE_INSTALLER = "33f7b1de391744d4b4a90349b931d71f42b0a873af58d800fa11f00dace8a812"


def archive_git(root, git, invoke, system, repo_name, revisions):
    shallow = git("rev-parse", "--is-shallow-repository").strip()
    require(shallow in (b"true", b"false"))
    if shallow == b"true":
        repo = root / "upgrade.git"
        repo.mkdir(mode=0o700)
        env = dict(system, HOME=str(repo), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")

        def command(*args, timeout=15):
            result = invoke("/usr/bin/git", *args, cwd=repo, env=env, timeout=timeout)
            require(result.returncode == 0)
            return result

        command("init", "--bare")
        result = command("fetch", "--no-tags", "--no-recurse-submodules", "--depth=1",
                         f"https://github.com/{repo_name}.git", *(sha for sha, _ in revisions), timeout=60)
        require(len(result.stdout) + len(result.stderr) <= 8192)

        def git(*args):
            return command("-C", str(repo), *args).stdout
    return git


def archive_payload(path):
    entries, physical = {}, set()
    source = {"fileobj": path} if hasattr(path, "read") else {"name": path}
    with tarfile.open(mode="r:gz", **source) as archive:
        for member in archive:
            require(member.name == r.PREFIX[:-1] or member.name.startswith(r.PREFIX))
            name = "." if member.name == r.PREFIX[:-1] else member.name[len(r.PREFIX):]
            physical_name = unicodedata.normalize("NFD", name).casefold()
            require(physical_name not in physical and (member.name == r.PREFIX[:-1] or all(
                part and part not in (".", "..") and not any(ord(char) < 32 or ord(char) == 127 for char in part)
                for part in name.split("/"))))
            require(member.isdir() or (name != "." and member.isreg()))
            physical.add(physical_name)
            entries[name] = (member.mode & 0o7777, None if member.isdir() else archive.extractfile(member).read())
    for name in entries:
        for parent in PurePosixPath(name).parents:
            if parent != PurePosixPath("."):
                require(str(parent) in entries and entries[str(parent)][1] is None)
    return entries


def manifest_digest(payload):
    rows = [[name, "dir" if body is None else "file", mode,
             None if body is None else hashlib.sha256(body).hexdigest()]
            for name, (mode, body) in sorted(payload.items())]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def validated_payload(path, expected, installer_hash):
    payload = archive_payload(path)
    require("." in payload and all(payload.get(name, (0, None))[1]
            for name in ("pals.py", "web/studio.js", "agents.py", "install.sh")))
    require(hashlib.sha256(payload["agents.py"][1]).hexdigest() == expected)
    require(hashlib.sha256(payload["install.sh"][1]).hexdigest() == installer_hash)
    require(manifest_digest(payload) == MANIFESTS.get(expected))
    return payload


def check_app(payload, app):
    for name, (mode, body) in payload.items():
        value = app[name]
        require(value[4] == body and (body is None or value[3] & 0o111 == mode & 0o111))
    for name in app.keys() - payload.keys():
        if name == ".":
            continue
        if name == "__pycache__":
            require(app[name][4] is None)
            continue
        cache = re.fullmatch(r"__pycache__/(.+)\.cpython-\d+\.pyc", name)
        require(cache and cache[1] + ".py" in payload and app[name][4] is not None)
