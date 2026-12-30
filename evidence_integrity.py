"""AgentGoWork existing report evidence integrity helper. NOT a QC verdict."""
import hashlib
import os
import re
import subprocess

# Explicit provenance of historical records, independently confirmed against
# the GitHub repository, exact result commit:path and original SHA256.
# Not a generic fallback; modified tuples and new unknown producers are rejected.
LEGACY_BINDINGS = {
    "agw-one-qc-baseline": [
        "liuxb99/workgraph",
        "d4446d22a577e0e84ce233e8082a59e4351b4003",
        "experiments/agw-one-qc-baseline.json",
        "92cd9291c6e226fcbff823444e984c2af95f243a4cd6bc4527c208670b76bd88"
    ],
    "p1-real-race": [
        "liuxb99/workgraph",
        "7a8f0a093feff9de71a587304da1dcf102c9f366",
        "experiments/p1-real-race.json",
        "0580446d8872adf90edce45ba5aae23876a6152804b480b0a8fd30f0c3fe1a38"
    ],
    "agw-ul7-hailo-benchmark": [
        "liuxb99/workgraph",
        "10e858fac9bd506f6bf9c29f5ef6483d7861ccef",
        "experiments/agw-ul7-hailo-benchmark.json",
        "cfac428e0338011bb440f7b9c344adece01f85d0b12ba6756cb713e8d3489a4e"
    ],
    "agw-hailo-r2-pose": [
        "liuxb99/workgraph",
        "00951164881e451791601ada62819e0d25887b10",
        "experiments/agw-hailo-r2-pose.json",
        "c6e434a263a1a85666ec58390af2d8332d5223f21f15a13866474719339ca49e"
    ],
    "agw-hailo-r3-one-imaging": [
        "liuxb99/workgraph",
        "2ec0243c50ae17a55a52470fadb4a6d255de8018",
        "experiments/agw-hailo-r3-one-imaging.json",
        "ec6e6eff7b452ca55222a67854aac294bb2e3d187a0868781395e1a26444f9e1"
    ],
    "agw-hailo-r4-doc-recog": [
        "liuxb99/workgraph",
        "14b1afadf269e1c500b2e3af5b30326840d8ffbb",
        "experiments/agw-hailo-r4-doc-recog.json",
        "9c460924fbe0b0fc77a818aa6e1b84dc551f419ac7a8af46d93eeccfc303473a"
    ],
    "agw-hailo-r5-multimodal-kb": [
        "liuxb99/workgraph",
        "e8732a42c36152257bac069e57f1c6ed7a7888d1",
        "experiments/agw-hailo-r5-multimodal-kb.json",
        "e0d86e3559597b6d0a65df0a928b530af675a2026dd2bde69ba41dd2370f86d9"
    ],
    "agw-hailo-r6-small-llm": [
        "liuxb99/workgraph",
        "4c93780f4a4823fa62e16e7025637b06cc9fb069",
        "experiments/agw-hailo-r6-small-llm.json",
        "2f79fc278d167e8ff9c9b4b37834b915668c8e9903b50526971c8ad2a290f46e"
    ],
    "agw-hailo-r7-compiler": [
        "liuxb99/workgraph",
        "5f5e3b089a6d3116c2adc6e4fbf645e25d0ff3da",
        "experiments/agw-hailo-r7-compiler.json",
        "e365356baac6c8ca70c923457eee1836c97ed0f94adf1efa2369fd4a5eee800a"
    ],
    "agw-hailo-r8-engine": [
        "liuxb99/workgraph",
        "58b4c5e004f881a2549decae5a44aaa98a6136ab",
        "experiments/agw-hailo-r8-engine.json",
        "65b336e53760bc4ccd3bbcc9fe296ccb60d9f5d8bc2dc2e559284079a12ba72f"
    ]
}

def _git(git_exe, local, *args):
    return subprocess.run([git_exe, "-C", os.fspath(local), *args],
                          capture_output=True, timeout=30, check=False)

def _canonical_origin(raw):
    # Recognise standard GitHub HTTPS and SSH URLs, not arbitrary host aliases.
    text = raw.decode("utf-8", "strict").strip()
    m = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", text)
    return m.group(1).removesuffix(".git").lower() if m else None

def evidence_ok(t, git_exe, clones):
    """Return (integrity_ok, diagnostic); no claim about task QC."""
    ev = t.get("evidence") or {}
    commit, uri, want = t.get("commit"), ev.get("uri"), ev.get("sha256")
    if not isinstance(commit, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", commit) or not isinstance(want, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", want):
        return False, "未核驗: missing/invalid commit or SHA256"
    if not isinstance(uri, str) or not uri or uri.startswith(("/", "\\")) or "\\" in uri or any(p in ("", ".", "..") for p in uri.split("/")) or ":" in uri or any(ord(c) < 32 for c in uri):
        return False, "未核驗: invalid Git evidence path"
    repo = ev.get("source_repo")
    legacy = False
    if not repo:
        bind = LEGACY_BINDINGS.get(t.get("task_id"))
        if not bind or list(bind[1:]) != [commit, uri, want]:
            return False, "未核驗: source_repo missing; no exact legacy provenance"
        repo, legacy = bind[0], True
    if not isinstance(repo, str):
        return False, "未核驗: invalid source_repo"
    local = clones.get(repo.lower())
    if not local or not os.path.isdir(local):
        return False, f"未核驗: source_repo {repo} has no local clone"
    try:
        remote = _git(git_exe, local, "remote", "get-url", "origin")
        if remote.returncode != 0 or _canonical_origin(remote.stdout) != repo.lower():
            return False, f"未核驗: clone origin does not match {repo}"
        resolved = _git(git_exe, local, "rev-parse", "--verify", f"{commit}^{{commit}}")
        if resolved.returncode != 0 or resolved.stdout.strip().decode("ascii").lower() != commit.lower():
            return False, f"未核驗: exact result commit missing in {repo}"
        # Do not use universal newlines, str.encode(), a worktree file, or HEAD.
        # Git cat-file blob rejects a tree or non-blob object.
        raw = _git(git_exe, local, "cat-file", "blob", f"{commit}:{uri}")
        if raw.returncode != 0:
            return False, f"未核驗: evidence not retrievable at {commit}:{uri}"
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        return False, f"未核驗: local Git read failed for {repo}"
    got = hashlib.sha256(raw.stdout).hexdigest()
    ok = got == want.lower()
    if ok:
        return True, f"raw SHA256 {got} match ({repo}:{uri}; legacy provenance={legacy})"
    # Diagnostic only: never normalize evidence or update the expected digest.
    normalized_lf = hashlib.sha256(raw.stdout.replace(b"\r\n", b"\n")).hexdigest()
    return False, f"SHA256 MISMATCH raw={got} expected={want} LF={normalized_lf} ({repo}:{uri})"
