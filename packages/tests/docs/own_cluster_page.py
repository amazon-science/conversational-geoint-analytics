"""docs/deployment/own-cluster.md, read the way a reader runs it.

The page's tests share this: its bash blocks, the settings step 1 writes to
`site/env.sh`, the files its heredocs write, its commands with those settings
filled in, the Secrets and ConfigMaps its kubectl loops create, and its
numbered steps. Step 5 gives two blocks, of which a reader runs one.
"""

from __future__ import annotations

import re
import shlex
import subprocess  # nosec B404
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PAGE = REPO / "docs" / "deployment" / "own-cluster.md"

_HEREDOC = re.compile(r"cat > (site/\S+) <<('?)EOF'?\n(.*?)\nEOF", re.S)
_SHELL_ONLY = {"PWD", "OLDPWD", "SHLVL", "_", "HOME"}


def blocks(text: str | None = None) -> list[str]:
    """The bash blocks of the page, or of `text`, each without its indent."""
    found = re.findall(r"```bash\n(.*?)```", text or PAGE.read_text(), re.S)
    return [_dedent(b) for b in found]


def bash(leave_out: tuple[str, ...] = ()) -> str:
    """Every bash block of the page but `leave_out`, joined, with line
    continuations undone."""
    kept = [b for b in blocks() if b not in leave_out]
    return "\n".join(kept).replace("\\\n", " ")


def credential_blocks() -> dict[str, str]:
    """Step 5's two blocks: `helper` copies in the site's own helper, and `key`
    writes an evaluation helper that prints an access key."""
    found = [
        b
        for b in blocks()
        if "kubectl create secret generic aws-credential-process" in b
    ]
    keyed = [b for b in found if "cat > site/credentials.sh" in b]
    assert len(found) == 2 and len(keyed) == 1, "step 5 has no helper and key blocks"
    (helper,) = [b for b in found if b not in keyed]
    return {"helper": helper, "key": keyed[0]}


def run_with(variant: str) -> str:
    """The page's bash as a reader runs it with one of step 5's blocks."""
    others = tuple(b for name, b in credential_blocks().items() if name != variant)
    return bash(leave_out=others)


def steps() -> dict[int, str]:
    """Each numbered step's text, by its number."""
    parts = re.split(r"^## (\d+)\. ", PAGE.read_text(), flags=re.M)
    return {
        int(number): body.split("\n## ", 1)[0]
        for number, body in zip(parts[1::2], parts[2::2], strict=True)
    }


def _dedent(block: str) -> str:
    """A block nested in a list item, without its indent."""
    lines = block.splitlines()
    indent = min(
        (len(line) - len(line.lstrip()) for line in lines if line.strip()), default=0
    )
    return "\n".join(line[indent:] for line in lines) + "\n"


def heredocs() -> dict[str, tuple[bool, str]]:
    """Each `cat > site/<file> <<EOF` block: is the delimiter quoted, its body."""
    return {
        name: (bool(quoted), body)
        for name, quoted, body in _HEREDOC.findall(bash().replace(" \nEOF", "\nEOF"))
    }


def settings(env_sh: str | None = None) -> dict[str, str]:
    """What `source site/env.sh` exports, run by bash as the reader's shell runs
    it. `env_sh` replaces the page's own file."""
    body = env_sh if env_sh is not None else heredocs()["site/env.sh"][1]
    with tempfile.NamedTemporaryFile("w", suffix=".sh") as script:
        script.write(body + "\n")
        script.flush()
        out = subprocess.run(  # nosec B603 B607
            [
                "env",
                "-i",
                "bash",
                "--noprofile",
                "--norc",
                "-c",
                'source "$1" && env',
                "_",
                script.name,
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    found = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return {k: v for k, v in found.items() if k not in _SHELL_ONLY}


def mlops_settings() -> dict[str, str]:
    """The settings with the commented MLOps lines of site/env.sh in place."""
    body = heredocs()["site/env.sh"][1]
    lines = body.splitlines()
    uncommented = [re.sub(r"^# (export \w+=)", r"\1", line) for line in lines]
    assert uncommented != lines, "site/env.sh has no MLOps variant"
    return settings("\n".join(uncommented))


def expand(text: str, variables: dict[str, str]) -> str:
    return re.sub(
        r"\$\{?(\w+)\}?", lambda m: variables.get(m.group(1), m.group(0)), text
    )


def write_site(root: Path, variables: dict[str, str] | None = None) -> Path:
    """The page's site/ files under `root`, as its heredocs write them."""
    variables = variables or settings()
    for name, (quoted, body) in heredocs().items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((body if quoted else expand(body, variables)) + "\n")
    return root


def commands(prefix: str, variables: dict[str, str] | None = None) -> list[list[str]]:
    """Each command line starting with `prefix`, settings filled in, as words."""
    variables = variables or settings()
    return [
        shlex.split(expand(line, variables))
        for line in bash().splitlines()
        if line.startswith(prefix)
    ]


def files(words: list[str], site: Path, flag: str = "-f") -> list[Path]:
    """The files a command passes with `flag`, site/ ones under `site`."""
    return [
        site / f if f.startswith("site/") else REPO / f
        for given, f in zip(words, words[1:], strict=False)
        if given == flag
    ]


def created(
    variables: dict[str, str] | None = None, text: str | None = None
) -> dict[tuple[str, str], set[str]]:
    """(namespace, name) → keys of every Secret and ConfigMap the page creates,
    or that `text`, some of the page's bash, creates."""
    variables = variables or settings()
    text = bash() if text is None else text
    made: dict[tuple[str, str], set[str]] = {}
    lines = []
    for namespaces, body in re.findall(
        r"for ns in ([^;]+); do\n(.*?)\ndone", text, re.S
    ):
        for ns in expand(namespaces, variables).split():
            lines += [line.replace('"$ns"', ns) for line in body.splitlines()]
    lines += [line for line in text.splitlines() if line.startswith("kubectl create")]
    for line in lines:
        found = re.search(
            r"kubectl create (?:secret \S+|configmap) (\S+) -n (\S+)", line
        )
        if found:
            keys = set(re.findall(r"--from-(?:literal|file)=([\w.-]+)=", line))
            made[(found.group(2), found.group(1))] = keys
    return made
