#!/usr/bin/env python3
"""Stateful command boundaries for the guided installer. No network or system writes."""
import base64
import json
import os
from pathlib import Path
import shutil
import sys

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
root = Path(os.environ["FIXTURE"])
state_file = root / "state.json"
state = json.loads(state_file.read_text())
repo = root / "data/flatpak/repo"
published = Path(__file__).resolve().with_name("nova.flatpakrepo")
feed = "https://updates.papi-ux.com/nova"
flathub = "https://dl.flathub.org/repo"
app = "com.papi_ux.Nova"
runtime = "runtime/org.kde.Platform/x86_64/6.10"
fp = "58017EDFFA9F803E07ED26F835F13F14FAAD15CC"
version = "1.5.0-1"
commit = "a" * 64


def record(filename):
    with (root / filename).open("a") as stream:
        stream.write(json.dumps([tool, *args]) + "\n")


def effect():
    record("effects")
    if state.get("fail") == [tool, args[0]]:
        print("fixture command failed")
        sys.exit(23)


def save():
    state_file.write_text(json.dumps(state))


def reject():
    sys.exit(f"Unexpected fixture command: {tool} {args}")


def inside(path, directory):
    value = Path(path).resolve()
    if directory.resolve() not in value.parents:
        reject()
    return value


owned_tmp = inside(os.environ["TMPDIR"], root)
record("calls")
if tool == "id":
    if args == ["-u"]:
        print(state.get("uid", 1000))
    elif args == ["-un"]:
        print("player")
    else:
        reject()
elif tool == "uname":
    if args == ["-m"]:
        print(state.get("arch", "x86_64"))
    elif args == ["-r"]:
        print("fixture-kernel")
    else:
        reject()
elif tool == "stat":
    if args == ["/run/ostree-booted"]:
        sys.exit(0 if state.get("ostree") else 1)
    if args == ["/usr/lib/modules/fixture-kernel/."]:
        sys.exit(1 if state.get("kernel_missing") else 0)
    reject()
elif tool == "cat":
    if args == ["/etc/os-release"]:
        sys.stdout.write((root / "os-release").read_text())
    elif args == ["/etc/pacman.conf"]:
        sys.stdout.write((root / "pacman.conf").read_text())
    elif args:
        for name in args:
            sys.stdout.buffer.write(inside(name, root).read_bytes())
    else:
        shutil.copyfileobj(sys.stdin.buffer, sys.stdout.buffer)
elif tool == "sudo":
    record("privilege")
    command = list(args)
    while command and command[0] in ("-n", "-H"):
        command.pop(0)
    if not command or command[0] not in {"install", "rpm", "rpm-ostree", "pacman", "pacman-key", "tee", "dnf", "polaris"}:
        reject()
    os.execv(str(root / "bin" / command[0]), command)
elif tool == "curl":
    effect()
    if args[-1].endswith("/PUBLISHED_TAG"):
        print("v1.5.0")
    elif args[-1].endswith("/polaris.gpg"):
        if "--output" in args:
            inside(args[args.index("--output") + 1], owned_tmp).write_text("Polaris fixture key")
        else:
            print("Polaris fixture key")
    elif args[-1] == feed + "/nova.flatpakrepo":
        target = inside(args[args.index("--output") + 1], owned_tmp)
        target.write_bytes(b"bad descriptor" if state.get("bad_descriptor") else published.read_bytes())
    else:
        reject()
elif tool == "rpmkeys":
    inside(args[1], owned_tmp)
    if "--list" in args:
        print(state.get("rpm_fingerprint", fp).lower() + " issuer")
    elif "--import" not in args:
        reject()
elif tool == "rpm":
    packages = state["packages"]
    if args[0] == "-q":
        if args[-1] not in packages:
            sys.exit(1)
        if "--quiet" not in args:
            print(packages[args[-1]])
    elif args[:1] == ["-qa"]:
        print("\n".join(packages))
    elif args[0] == "--import":
        effect()
    elif args[0] == "-e":
        effect()
        if state.get("dependent"):
            sys.exit(11)
        for name in args[1:]:
            del packages[name]
        save()
    else:
        reject()
elif tool == "dnf" and args[:1] in (["install"], ["upgrade"]):
    effect()
    for name in args[2:]:
        state["packages"][name] = version
    save()
elif tool == "install":
    effect()
    if args[-1] not in ("/etc/pki/rpm-gpg/RPM-GPG-KEY-polaris", "/etc/yum.repos.d/polaris.repo"):
        reject()
    shutil.copyfile(inside(args[-2], owned_tmp), root / Path(args[-1]).name)
elif tool == "polaris" and args == ["--setup-host"]:
    effect()
    print("Linux host setup complete.")
elif tool == "rpm-ostree":
    if args == ["status", "--pending-exit-77"]:
        sys.exit(state.get("ostree_status", 77 if state.get("pending") else 0))
    if args[0] not in ("install", "uninstall"):
        reject()
    effect()
    if args[0] == "uninstall" or "polaris" not in state["packages"]:
        state["pending"] = True
    save()
elif tool == "pacman":
    if args[:1] == ["-Q"]:
        if args[1] not in state["packages"]:
            sys.exit(1)
        print(args[1], state["packages"][args[1]])
    elif args == ["-Qq"]:
        print("\n".join(state["packages"]))
    elif args[:1] == ["-R"]:
        effect()
        for name in args[2:]:
            del state["packages"][name]
        save()
    elif args[:1] == ["-Syu"]:
        effect()
        state["packages"]["polaris"] = version
        save()
    else:
        reject()
elif tool == "pacman-key":
    effect()
    if args == ["--add", "-"]:
        sys.stdin.buffer.read()
elif tool == "tee" and args == ["-a", "/etc/pacman.conf"]:
    effect()
    with (root / "pacman.conf").open("ab") as stream:
        shutil.copyfileobj(sys.stdin.buffer, stream)
elif tool == "systemctl" and args == ["--user", "is-active", "polaris.service"]:
    print(state.get("service", "inactive"))
    sys.exit(0 if state.get("service") == "active" else 3)
elif tool == "flatpak" and args == ["ps", "--columns=application"]:
    if state.get("ps_failed"):
        sys.exit(9)
    if state.get("client_running"):
        print(app)
elif tool == "flatpak":
    if "--user" not in args:
        reject()
    action = args[0]
    refs, remotes = state["refs"], state["remotes"]
    if action == "remotes":
        for name, row in remotes.items():
            print(name, *row, sep="\t")
    elif action == "list":
        kind = "app/" if "--app" in args else "runtime/"
        for ref, (origin, _) in refs.items():
            if ref.startswith(kind):
                fields = ref[len(kind):].split("/")
                if "--columns=application,arch,branch,origin" in args:
                    fields.append(origin)
                print(*fields, sep="\t")
    elif action == "info":
        ref = args[-1]
        if ref not in refs:
            sys.exit(1)
        origin, revision = refs[ref]
        fields = {"--show-origin": origin, "--show-commit": revision, "--show-ref": ref,
                  "--show-runtime": runtime.removeprefix("runtime/")}
        print(fields[args[2]])
    elif action == "remote-add":
        effect()
        name, source = args[-2:]
        if name in remotes:
            sys.exit(12)
        if name == "nova":
            local = inside(source, owned_tmp)
            if local.read_bytes() != published.read_bytes():
                reject()
            repo.mkdir(parents=True, exist_ok=True)
            config = '[remote "nova"]\nurl=' + feed + '/repo\ngpg-verify=true\ngpg-verify-summary=true\n'
            (repo / "config").write_text(config)
            key = local.read_text().split("GPGKey=")[1].strip()
            (repo / "nova.trustedkeys.gpg").write_bytes(base64.b64decode(key))
            remotes[name] = [feed + "/repo", ""]
        elif name == "flathub" and source == flathub + "/flathub.flatpakrepo":
            remotes[name] = [flathub, ""]
        else:
            reject()
        save()
    elif action in ("install", "update", "uninstall"):
        ref = args[-1]
        if ref not in (runtime, f"app/{app}/x86_64/stable", f"app/{app}/x86_64/beta"):
            reject()
        effect()
        if action == "uninstall":
            del refs[ref]
        elif action == "install":
            if ref.startswith("app/") and runtime not in refs:
                sys.exit(13)
            if not state.get("missing_app") or ref == runtime:
                refs[ref] = [args[-2], commit]
        elif action == "update":
            refs[ref][1] = commit
        save()
    else:
        reject()
else:
    reject()
