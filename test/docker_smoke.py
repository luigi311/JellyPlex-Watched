from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _docker(
    arguments: list[str], *, capture_output: bool = False
) -> subprocess.CompletedProcess[str]:
    if not arguments or arguments[0] != "run":
        raise ValueError("Docker smoke commands must start with run")
    docker_arguments = [
        "run",
        "--env",
        f"PUID={os.getuid()}",
        "--env",
        f"PGID={os.getgid()}",
        *arguments[1:],
    ]
    return subprocess.run(
        ["docker", *docker_arguments],
        cwd=ROOT,
        check=False,
        capture_output=capture_output,
        text=True,
    )


def _check_startup_paths(image: str) -> None:
    sample_result = _docker(
        [
            "run",
            "--rm",
            "--env",
            "ENV_FILE=/app/missing.env",
            "--env",
            "YAML_FILE=/app/config/config.yaml",
            "--volume",
            f"{ROOT / 'sample.config.yaml'}:/app/config/config.yaml:ro",
            image,
            "python",
            "-m",
            "src.runtime_paths",
        ],
        capture_output=True,
    )
    if sample_result.returncode:
        raise RuntimeError(sample_result.stderr)

    with tempfile.TemporaryDirectory(prefix="jpw-protected-config-") as directory:
        protected_file = Path(directory) / "config.yaml"
        protected_file.write_text(
            (ROOT / "sample.config.yaml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        protected_file.chmod(0o600)
        protected_result = _docker(
            [
                "run",
                "--rm",
                "--env",
                "ENV_FILE=/app/missing.env",
                "--env",
                "YAML_FILE=/app/config/config.yaml",
                "--volume",
                f"{protected_file}:/app/config/config.yaml:ro",
                image,
                "python",
                "-m",
                "src.runtime_paths",
            ],
            capture_output=True,
        )
        if protected_result.returncode:
            raise RuntimeError(
                "protected YAML startup failed; pass matching PUID/PGID:\n"
                + protected_result.stderr
            )

    with tempfile.TemporaryDirectory(prefix="jpw-docker-smoke-") as directory:
        config_dir = Path(directory)
        legacy_result = _docker(
            [
                "run",
                "--rm",
                "--env",
                "ENV_FILE=/app/.env",
                "--env",
                "YAML_FILE=/app/config/legacy-generated.yaml",
                "--volume",
                f"{config_dir}:/app/config",
                "--volume",
                f"{ROOT / 'test' / 'ci_plex.env'}:/app/.env:ro",
                image,
                "python",
                "-c",
                'from pathlib import Path; from src.settings import load_settings; load_settings(); assert Path("/app/config/legacy-generated.yaml").exists()',
            ],
            capture_output=True,
        )
        if legacy_result.returncode:
            raise RuntimeError(legacy_result.stderr)


def _check_non_root_startup(image: str) -> None:
    container_uid = os.getuid() or 1000
    container_gid = os.getgid() if os.getuid() else 1000
    values = {
        "PLEX_BASEURL": "http://plex.invalid",
        "PLEX_TOKEN": "synthetic-plex-token",
        "JELLYFIN_BASEURL": "http://jellyfin.invalid",
        "JELLYFIN_TOKEN": "synthetic-jellyfin-token",
        "LOG_FILE": "/tmp/jpw-non-root/log.log",
        "MARK_FILE": "/tmp/jpw-non-root/mark.log",
    }
    startup_check = "\n".join([
        "import os",
        "from pathlib import Path",
        "from src.settings import load_settings",
        "settings = load_settings()",
        f"assert os.geteuid() == {container_uid}",
        "assert len(settings.all_servers) == 2",
        "assert not Path('/app/config/config.yaml').exists()",
    ])
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".env") as env:
        env.write("".join(f"{name}={value}\n" for name, value in values.items()))
        env.flush()
        os.chmod(env.name, 0o600)
        if os.getuid() == 0:
            os.chown(env.name, container_uid, container_gid)
        for source in ("environment", "dotenv"):
            for read_only in (False, True):
                arguments = [
                    "run", "--rm", "--user", f"{container_uid}:{container_gid}",
                    "--tmpfs", "/tmp:rw,mode=1777",
                    "--env", "YAML_FILE=/app/config/config.yaml",
                ]
                if read_only:
                    arguments.append("--read-only")
                if source == "environment":
                    arguments.extend(["--env", "ENV_FILE=/app/missing.env"])
                    for name, value in values.items():
                        arguments.extend(["--env", f"{name}={value}"])
                else:
                    arguments.extend([
                        "--env", "ENV_FILE=/app/.env",
                        "--volume", f"{env.name}:/app/.env:ro",
                    ])
                arguments.extend([image, "python", "-c", startup_check])
                result = _docker(arguments, capture_output=True)
                if result.returncode:
                    raise RuntimeError(
                        f"non-root startup failed ({source}, read_only={read_only}):\n"
                        + result.stdout + result.stderr
                    )


def _check_invalid_configuration(image: str) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        suffix=".yaml",
        prefix="jpw-invalid-",
    ) as invalid_file:
        invalid_file.write(
            "plex:\n"
            "  - name: plex-only\n"
            "    baseurl: http://localhost:32400\n"
            "    token: docker-smoke-secret\n"
        )
        invalid_file.flush()
        result = _docker(
            [
                "run",
                "--rm",
                "--env",
                "ENV_FILE=/app/missing.env",
                "--env",
                "YAML_FILE=/app/config/invalid.yaml",
                "--volume",
                f"{invalid_file.name}:/app/config/invalid.yaml:ro",
                image,
                "python",
                "-m",
                "src.runtime_paths",
            ],
            capture_output=True,
        )

    output = result.stdout + result.stderr
    print(output, end="")
    if result.returncode == 0:
        raise RuntimeError("invalid one-server configuration unexpectedly succeeded")
    if "At least two servers" not in output:
        raise RuntimeError("startup failure did not identify the minimum topology error")
    if "docker-smoke-secret" in output:
        raise RuntimeError("startup failure exposed the synthetic credential")


def _check_login_without_configuration(image: str) -> None:
    # `login` must run before any configuration exists. --help stops before
    # plex.tv is contacted.
    result = _docker(
        [
            "run",
            "--rm",
            "--env",
            "ENV_FILE=/app/missing.env",
            "--env",
            "YAML_FILE=/app/config/missing.yaml",
            image,
            "login",
            "plex",
            "--help",
        ],
        capture_output=True,
    )
    if result.returncode:
        raise RuntimeError("login without configuration failed:\n" + result.stderr)
    if "plex.tv/link" not in result.stdout:
        raise RuntimeError("login help did not describe the plex.tv/link flow")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Docker startup smoke checks.")
    parser.add_argument("--image", required=True)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    _check_startup_paths(args.image)
    _check_non_root_startup(args.image)
    _check_invalid_configuration(args.image)
    _check_login_without_configuration(args.image)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
