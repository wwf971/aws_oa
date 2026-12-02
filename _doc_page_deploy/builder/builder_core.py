# a builder of the deployment service: the program that makes the bundle of a
# build (@react-doc/backend_remote/deploy/doc/remote-deploy-contract.md#a-builder).
# it runs wherever the main project of react-doc runs with its dependencies:
# a desk (../builder_run.py), later a container. the service itself builds
# nothing, and knows a builder only by what it asks at the maintenance door.
#
#   Builder(door, transfer, build_fn, name, toolchain).take_one()
#     POST /maintain/build/take      -> an order, or nothing waits
#     the source                     its zip read and opened: one folder as a desk has it
#     the packages of the order      one the toolchain brings itself is its own; another
#                                    one is taken from the zip of its commit
#     build_fn(workspace, out, …)    the main project builds the workspace folder
#     POST /maintain/build/upload    where the bundle goes, then its bytes put there
#     POST /maintain/build/done      built, with the list of its files; or failed, with why
#
# what it is handed, so the same code runs against a deployed service and one
# in memory:
#   door(user_id, method, path, args) -> { code, message, data }   the maintenance door
#   transfer.get_file(url, path), transfer.put_file(url, header_map, path) -> http status
#   build_fn(dir_workspace, dir_out, dir_package_list, log)         raises BuildFailure
#
# what is not as the environment of a build expects is a NOTE of the build,
# never a failure: a main project of another version or commit, a package the
# toolchain brings at another commit, a package whose zip was not answered.
#
# only the standard library (and the node of the machine, in react_doc_build).

import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile

LOG_TAIL_LENGTH = 400
BUILD_TIMEOUT_SEC_DEFAULT = 900
CHUNK_SIZE = 1024 * 1024


class BuildFailure(Exception):
    """a build that did not come out: said to the person, in words."""


class HttpTransfer:
    """the addresses a service answers, used over http: a signed url of a
    store of objects."""

    def get_file(self, url, path):
        with urllib.request.urlopen(url) as response, open(path, "wb") as f:
            shutil.copyfileobj(response, f, CHUNK_SIZE)

    def put_file(self, url, header_map, path):
        with open(path, "rb") as f:
            data = f.read()
        request = urllib.request.Request(url, data=data, method="PUT", headers=dict(header_map, **{"Content-Length": str(len(data))}))
        try:
            with urllib.request.urlopen(request) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code


def toolchain_read(dir_react_doc):
    """what a checkout of react-doc is: its name and version (package.json of
    its frontend), and the commit it is at, marked when files differ from it."""
    path_package = os.path.join(dir_react_doc, "main", "frontend", "package.json")
    if not os.path.isfile(path_package):
        raise SystemExit(f"{dir_react_doc} is no checkout of react-doc: {path_package} is not there")
    with open(path_package, encoding="utf-8") as f:
        package = json.load(f)
    commit = ""
    try:
        commit = subprocess.run(["git", "-C", str(dir_react_doc), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20).stdout.strip()
        if commit and subprocess.run(["git", "-C", str(dir_react_doc), "status", "--porcelain"], capture_output=True, text=True, timeout=60).stdout.strip():
            commit += "+changes"
    except (OSError, subprocess.SubprocessError):
        pass
    return {"name": str(package.get("name") or "react-doc"), "version": str(package.get("version") or ""), "commit": commit}


def package_own_find(dir_react_doc, name, dir_package_own_list=()):
    """the folder of a package the builder brings itself, or None: one of
    the checkout (its package/ folder), or one lying in a folder of packages
    the builder was given beside it (dir_package_own_list: each a folder
    holding packages, {dir}/{name}/doc-package.yaml)."""
    for dir_base in [os.path.join(dir_react_doc, "package")] + [str(one) for one in dir_package_own_list]:
        dir_package = os.path.join(dir_base, name)
        if os.path.isfile(os.path.join(dir_package, "doc-package.yaml")):
            return dir_package
    return None


def page_package_install(dir_source, timeout_sec, log):
    """the npm packages a doc page of the source names itself (its package.json:
    a package of react-doc kept as a doc page, the libraries of its components),
    installed in its folder before the build: from its package-lock.json when it
    has one (npm ci), exactly. no install script runs (--ignore-scripts): what
    is built is what an account pushed, and a builder runs nothing of it."""
    dir_page_all = os.path.join(dir_source, "page")
    if not os.path.isdir(dir_page_all):
        return
    for alias in sorted(os.listdir(dir_page_all)):
        dir_page = os.path.join(dir_page_all, alias)
        path_manifest = os.path.join(dir_page, "package.json")
        if not os.path.isfile(path_manifest):
            continue
        try:
            with open(path_manifest, encoding="utf-8") as f:
                manifest = json.load(f)
        except (OSError, ValueError):
            log(f"{alias}: its package.json does not read, no package is installed for it")
            continue
        if not (manifest.get("dependencies") or {}):
            continue
        is_locked = os.path.isfile(os.path.join(dir_page, "package-lock.json"))
        command = ["npm", "ci" if is_locked else "install", "--ignore-scripts", "--no-audit", "--no-fund", "--loglevel=error"]
        log(f"{alias}: npm {command[1]} --ignore-scripts ({len(manifest['dependencies'])} package(s) of its own)")
        try:
            done = subprocess.run(command, cwd=dir_page, capture_output=True, text=True, timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            raise BuildFailure(f"the npm packages of {alias} were not installed within {timeout_sec} seconds")
        if done.returncode != 0:
            tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["npm failed"]
            raise BuildFailure(f"the npm packages of {alias} were not installed: {tail[0][:LOG_TAIL_LENGTH]}")


def react_doc_build_make(dir_react_doc, timeout_sec=BUILD_TIMEOUT_SEC_DEFAULT, dir_package_own_list=()):
    """build_fn of a checkout of react-doc: `react-doc build {workspace} --out {dir}`,
    as on a desk (@react-doc/main/doc_page_impl_cli.md). dir_package_own_list:
    the folders of packages the builder brings beside its checkout, searched
    by every build."""
    path_cli = os.path.join(dir_react_doc, "main", "frontend", "cli", "doc-cli.js")

    def build(dir_workspace, dir_out, dir_package_list, log):
        page_package_install(os.path.dirname(dir_workspace), timeout_sec, log)
        command = ["node", path_cli, "build", dir_workspace, "--out", dir_out, "--kind", "workspace"]
        for dir_package in list(dir_package_list) + [str(one) for one in dir_package_own_list]:
            command += ["--package-dir", dir_package]
        log(f"$ react-doc build {os.path.basename(dir_workspace)} --out {os.path.basename(dir_out)}" + "".join(" --package-dir …" for _one in dir_package_list))
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            raise BuildFailure(f"the build did not end within {timeout_sec} seconds")
        for line in (done.stdout + done.stderr).splitlines():
            log(line)
        if done.returncode != 0 or not os.path.isfile(os.path.join(dir_out, "index.html")):
            tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no index.html was written"]
            raise BuildFailure(f"react-doc build failed: {tail[0][:LOG_TAIL_LENGTH]}")

    return build


def zip_extract_safe(path_zip, dir_out, prefix=""):
    """the files of a zip below a prefix, written below dir_out at their
    paths (the prefix cut off). a name that would leave dir_out is skipped."""
    count = 0
    dir_root = os.path.normpath(dir_out)
    prefix = prefix.strip("/")
    prefix = f"{prefix}/" if prefix else ""
    with zipfile.ZipFile(path_zip) as zip_file:
        for info in zip_file.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            path = os.path.normpath(os.path.join(dir_root, *info.filename[len(prefix):].split("/")))
            if not path.startswith(dir_root + os.sep):
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with zip_file.open(info) as source, open(path, "wb") as f:
                shutil.copyfileobj(source, f, CHUNK_SIZE)
            count += 1
    return count


def dir_zip(dir_from, path_zip):
    """a folder as one zip, every file at its path -> [{ path, size }]."""
    file_list = []
    with zipfile.ZipFile(path_zip, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for dir_path, dir_name_list, file_name_list in os.walk(dir_from):
            dir_name_list.sort()
            for name in sorted(file_name_list):
                path_full = os.path.join(dir_path, name)
                path = os.path.relpath(path_full, dir_from).replace(os.sep, "/")
                zip_file.write(path_full, path)
                file_list.append({"path": path, "size": os.path.getsize(path_full)})
    return sorted(file_list, key=lambda one: one["path"])


class Builder:
    """door, transfer, build_fn: see the head of this file. name: what the
    builder is known by. toolchain: { name, version, commit } of what it
    builds with. package_own_find(name) -> the folder of a package the
    toolchain brings itself, or None."""

    def __init__(self, door, transfer, build_fn, name, toolchain, package_own_find=None, work_dir_make=None, say=print):
        self.door = door
        self.transfer = transfer
        self.build_fn = build_fn
        self.name = name
        self.toolchain = toolchain
        self.package_own_find = package_own_find or (lambda name: None)
        self.work_dir_make = work_dir_make or (lambda: tempfile.TemporaryDirectory(prefix="deploy-build-"))
        self.say = say

    def ask(self, user_id, path, args):
        answer = self.door(user_id, "POST", path, args)
        if answer.get("code") != 0:
            raise BuildFailure(f"the service answered {path} with {answer.get('code')}: {answer.get('message')}")
        return answer.get("data") or {}

    def take_one(self):
        """one build made, when one waits. returns the build as the service
        answered it at the end, or None when nothing waited."""
        order = self.ask("", "/maintain/build/take", {"builder": {"name": self.name, "toolchain": self.toolchain}})["order"]
        if order is None:
            return None
        self.say(f"build {order['buildId']} of the account {order['userId']}: taken")
        return self.order_run(order)

    def order_run(self, order):
        ident = {"buildId": order["buildId"], "takeId": order["takeId"]}
        user_id = order["userId"]
        log_list = []
        note_list = []

        def log(text):
            log_list.append(str(text))

        with self.work_dir_make() as dir_work:
            path_log = os.path.join(dir_work, "log.txt")

            def log_send():
                with open(path_log, "w", encoding="utf-8") as f:
                    f.write("\n".join(log_list) + "\n")
                try:
                    self.part_send(user_id, ident, "log", path_log)
                except BuildFailure as error:
                    self.say(f"  the log was not kept: {error}")

            try:
                file_list, path_bundle = self.build(order, dir_work, log, note_list)
                self.part_send(user_id, ident, "bundle", path_bundle)
                log(f"the bundle is put: {len(file_list)} files")
                log_send()
                size = sum(one["size"] for one in file_list)
                build = self.ask(user_id, "/maintain/build/done", dict(ident, isOk=True, noteList=note_list, result={
                    "fileCount": len(file_list), "size": size, "zipSize": os.path.getsize(path_bundle), "fileList": file_list,
                }))["build"]
                self.say(f"build {order['buildId']}: built, {len(file_list)} files")
                return build
            except Exception as error:
                message = str(error) if isinstance(error, BuildFailure) else f"the builder failed: {type(error).__name__}: {error}"
                log(message)
                log_send()
                self.say(f"build {order['buildId']}: failed: {message}")
                answer = self.door(user_id, "POST", "/maintain/build/done", dict(ident, isOk=False, message=message, noteList=note_list))
                return (answer.get("data") or {}).get("build")

    def build(self, order, dir_work, log, note_list):
        """the bundle of an order made in dir_work -> (its files, the path of its zip)."""
        path_source = os.path.join(dir_work, "source.zip")
        self.transfer.get_file(order["source"]["url"], path_source)
        dir_source = os.path.join(dir_work, "source")
        count = zip_extract_safe(path_source, dir_source)
        log(f"the source: {count} files")
        expect = (order.get("expect") or {}).get("mainProject")
        if expect:
            commit = self.toolchain.get("commit") or ""
            if expect.get("commitSha") and not commit.startswith(expect["commitSha"]):
                note_list.append(f"The environment names the main project at commit {expect['commitSha'][:10]}; the builder {self.name} built with {commit[:10] or 'an unknown commit'}" + ("+changes" if commit.endswith("+changes") else "") + ".")
            elif commit.endswith("+changes"):
                note_list.append(f"The builder {self.name} built with files that differ from commit {commit[:10]}.")
            if expect.get("version") and self.toolchain.get("version") and expect["version"] != self.toolchain["version"]:
                note_list.append(f"The environment names the main project at version {expect['version']}; the builder has {self.toolchain['version']}.")
        dir_package = os.path.join(dir_work, "package")
        is_package_taken = False
        for one in order.get("packageList") or []:
            if self.package_own_find(one["name"]) is not None:
                log(f"the package {one['name']}: the builder's own")
                continue
            if not one.get("url"):
                note_list.append(f"The package {one['name']} of the environment could not be fetched: the build goes on without it.")
                continue
            path_commit = os.path.join(dir_work, f"commit-{one['name']}.zip")
            self.transfer.get_file(one["url"], path_commit)
            if zip_extract_safe(path_commit, os.path.join(dir_package, one["name"]), one.get("path") or "") == 0:
                note_list.append(f"The commit of the package {one['name']} holds nothing at {one.get('path')}.")
                continue
            os.remove(path_commit)
            is_package_taken = True
            log(f"the package {one['name']}: taken from commit {str(one.get('commitSha') or '')[:10]}")
        for note in note_list:
            log(f"note: {note}")
        dir_out = os.path.join(dir_work, "out")
        self.build_fn(os.path.join(dir_source, order["workspaceDir"]), dir_out, [dir_package] if is_package_taken else [], log)
        path_bundle = os.path.join(dir_work, "bundle.zip")
        file_list = dir_zip(dir_out, path_bundle)
        if not file_list:
            raise BuildFailure("the build wrote no file")
        return file_list, path_bundle

    def part_send(self, user_id, ident, part, path):
        begun = self.ask(user_id, "/maintain/build/upload", dict(ident, part=part, size=os.path.getsize(path)))
        status = self.transfer.put_file(begun["url"], begun["headerMap"], path)
        if not 200 <= int(status) < 300:
            raise BuildFailure(f"the {part} was refused where it was put ({status})")
