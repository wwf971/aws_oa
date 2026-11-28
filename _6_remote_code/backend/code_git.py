# git for the code service: a repository cloned from its url into a folder,
# that folder as one zip, and the file tree of one commit as one zip. no aws
# here, and no git program: dulwich is git written in python, so the same
# code runs in a lambda, in a container and on a desk.
#
#   url_parse(url, host_allow_list)       the url of a repository, as the service keeps it
#   repo_clone(url, dir_repo, depth)      a bare repository: what a .git folder holds
#   repo_zip / repo_unzip                 that folder <-> one zip file
#   repo_summary(dir_repo)                its branches and tags, its default branch, its latest commits
#   commit_resolve(dir_repo, ref)         a branch, a tag or a sha -> the sha of a commit
#   commit_read(dir_repo, sha)            who made it, when, its message
#   commit_tree_zip(dir_repo, sha, path)  the files of that commit as one zip, and their list
#
# a refusal a person can do something about (a url that is none, a ref the
# repository has not) is a GitError; anything else is a failure of the action
# that asked.

import io
import os
import re
import stat
import zipfile

# what a list kept in a row may hold
REF_COUNT_MAX = 200
COMMIT_RECENT_COUNT_MAX = 30
MESSAGE_LENGTH_MAX = 2000
SUMMARY_LENGTH_MAX = 200

SHA_REGEX = re.compile(r"^[0-9a-f]{40}$")
SHA_PREFIX_REGEX = re.compile(r"^[0-9a-f]{7,40}$")
# a path of two segments, each of the characters a host of repositories allows
REPO_PATH_REGEX = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")
URL_HTTPS_REGEX = re.compile(r"^https://([A-Za-z0-9.-]+)/(.+)$")
URL_SSH_REGEX = re.compile(r"^(?:ssh://)?git@([A-Za-z0-9.-]+)[:/](.+)$")

REF_KIND_BRANCH = "branch"
REF_KIND_TAG = "tag"

MODE_LINK = 0o120000
MODE_SUBMODULE = 0o160000
FILE_KIND_FILE = "file"
FILE_KIND_LINK = "link"
FILE_KIND_SUBMODULE = "submodule"

# a zip entry cannot be dated before 1980
ZIP_TIME_MIN = (1980, 1, 1, 0, 0, 0)


class GitError(Exception):
    """what a person is told: a url that names no repository, a ref the
    repository has not."""


# ------------------------------------------------------------------- the url


def url_parse(url, host_allow_list):
    """the url of a repository as a person pastes it -> { url, host, owner,
    name }, url being the one https form the service keeps and fetches from.
    taken: https://{host}/{owner}/{name} with or without .git, a page of the
    repository below it (/tree/main), and the ssh form git@{host}:{owner}/{name}.git.
    only a host of host_allow_list is fetched from: the service never reaches
    an address a person makes up."""
    text = (url or "").strip() if isinstance(url, str) else ""
    match = URL_HTTPS_REGEX.match(text) or URL_SSH_REGEX.match(text)
    if match is None:
        raise GitError("the url of a repository is like https://github.com/{owner}/{name}")
    host = match.group(1).lower()
    if host not in host_allow_list:
        raise GitError(f"repositories are fetched from {', '.join(host_allow_list)} only, not from {host}")
    # a page below the repository names it too: its first two segments
    path = "/".join(match.group(2).split("?")[0].split("#")[0].split("/")[:2])
    match_path = REPO_PATH_REGEX.match(path)
    if match_path is None:
        raise GitError("the url of a repository is like https://github.com/{owner}/{name}")
    owner, name = match_path.group(1), match_path.group(2)
    return {"url": f"https://{host}/{owner}/{name}", "host": host, "owner": owner, "name": name}


# ------------------------------------------------------------ the repository


def repo_clone(url, dir_repo, depth=None):
    """the repository of a url cloned into dir_repo as a bare repository
    (the content of a .git folder, no files checked out). depth: only that
    many commits back from every branch. url may be a folder of this machine
    where the caller allows it (the local test)."""
    from dulwich import porcelain
    from dulwich.errors import GitProtocolError, HangupException, NotGitRepository

    try:
        repo = porcelain.clone(url, dir_repo, bare=True, depth=depth or None, errstream=io.BytesIO())
    except (NotGitRepository, GitProtocolError, HangupException) as error:
        raise GitError(f"the repository could not be fetched from {url}: {type(error).__name__} {error}".strip())
    repo.close()


def repo_zip(dir_repo, path_zip):
    """the folder of a bare repository as one zip, its files at the top of
    the zip. the packs are compressed already, so they are stored as they are."""
    with zipfile.ZipFile(path_zip, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zip_file:
        for dir_current, dir_name_list, file_name_list in os.walk(dir_repo):
            dir_name_list.sort()
            for file_name in sorted(file_name_list):
                path = os.path.join(dir_current, file_name)
                name = os.path.relpath(path, dir_repo).replace(os.sep, "/")
                is_packed = name.startswith("objects/")
                zip_file.write(path, name, zipfile.ZIP_STORED if is_packed else zipfile.ZIP_DEFLATED)
    return os.path.getsize(path_zip)


def repo_unzip(path_zip, dir_repo):
    """the zip of a repository back into a folder. a name leading out of the
    folder is refused: a zip is data, also one we made."""
    dir_root = os.path.realpath(dir_repo)
    with zipfile.ZipFile(path_zip) as zip_file:
        for name in zip_file.namelist():
            path = os.path.realpath(os.path.join(dir_root, name))
            if path != dir_root and not path.startswith(dir_root + os.sep):
                raise GitError(f"the zip of the repository holds a path leading out of it: {name}")
        zip_file.extractall(dir_root)


def repo_summary(dir_repo):
    """what a repository row says of its zip: its default branch, the commit
    that branch is at, its branches and tags, and the latest commits of the
    default branch (so a person picks a commit instead of typing a sha)."""
    from dulwich.repo import Repo

    repo = Repo(dir_repo)
    try:
        ref_dict = {name.decode("utf-8", "replace"): sha.decode("ascii") for name, sha in repo.get_refs().items()}
        symref_dict = {
            name.decode("utf-8", "replace"): target.decode("utf-8", "replace")
            for name, target in repo.refs.get_symrefs().items()
        }
        ref_list = _ref_list_build(repo, ref_dict)
        head_target = symref_dict.get("HEAD", "")
        ref_default = head_target[len("refs/heads/"):] if head_target.startswith("refs/heads/") else ""
        head_sha = ref_dict.get("HEAD", "")
        if not ref_default and ref_list:
            ref_default = next((one["name"] for one in ref_list if one["kind"] == REF_KIND_BRANCH), "")
        if not head_sha:
            head_sha = next((one["sha"] for one in ref_list if one["name"] == ref_default), "")
        commit_recent_list = []
        if head_sha:
            for entry in repo.get_walker(include=[head_sha.encode("ascii")], max_entries=COMMIT_RECENT_COUNT_MAX):
                commit_recent_list.append(_commit_brief(entry.commit))
        return {
            "refDefault": ref_default,
            "headSha": head_sha,
            "refList": ref_list[:REF_COUNT_MAX],
            "refCount": len(ref_list),
            "commitRecentList": commit_recent_list,
            "isShallow": bool(repo.get_shallow()),
        }
    finally:
        repo.close()


def _ref_list_build(repo, ref_dict):
    """the branches and tags of a bare clone: a branch is refs/heads/{name}
    or, for the branches the clone only tracks, refs/remotes/origin/{name};
    a tag is peeled to the commit it names."""
    branch_dict = {}
    tag_dict = {}
    for name, sha in ref_dict.items():
        if name.startswith("refs/heads/"):
            branch_dict[name[len("refs/heads/"):]] = sha
        elif name.startswith("refs/remotes/origin/") and not name.endswith("/HEAD"):
            branch_dict.setdefault(name[len("refs/remotes/origin/"):], sha)
        elif name.startswith("refs/tags/"):
            try:
                sha = repo.get_peeled(name.encode("utf-8")).decode("ascii")
            except KeyError:
                pass
            tag_dict[name[len("refs/tags/"):]] = sha
    return [
        {"name": name, "kind": REF_KIND_BRANCH, "sha": branch_dict[name]} for name in sorted(branch_dict)
    ] + [{"name": name, "kind": REF_KIND_TAG, "sha": tag_dict[name]} for name in sorted(tag_dict)]


# ------------------------------------------------------------------ a commit


def commit_resolve(dir_repo, ref):
    """a branch, a tag, a sha (whole, or its first characters) or nothing
    (the default branch) -> the sha of the commit it names."""
    from dulwich.objects import Commit
    from dulwich.repo import Repo

    summary = repo_summary(dir_repo)
    text = (ref or "").strip()
    if not text:
        if not summary["headSha"]:
            raise GitError("the repository has no commit")
        return summary["headSha"]
    for one in summary["refList"]:
        if one["name"] == text:
            return one["sha"]
    if not SHA_PREFIX_REGEX.match(text):
        raise GitError(f"the repository has no branch or tag named {text}")
    repo = Repo(dir_repo)
    try:
        if SHA_REGEX.match(text):
            sha_list = [text] if text.encode("ascii") in repo.object_store else []
        else:
            sha_list = sorted(
                sha.decode("ascii") for sha in repo.object_store if sha.decode("ascii").startswith(text)
            )
        sha_list = [sha for sha in sha_list if isinstance(repo[sha.encode("ascii")], Commit)]
    finally:
        repo.close()
    if not sha_list:
        raise GitError(f"the repository holds no commit {text} (a fetch brings the newer ones)")
    if len(sha_list) > 1:
        raise GitError(f"{text} names {len(sha_list)} commits: give more of the sha")
    return sha_list[0]


def commit_read(dir_repo, sha):
    """a commit as its row says it."""
    from dulwich.repo import Repo

    repo = Repo(dir_repo)
    try:
        commit = repo[sha.encode("ascii")]
        info = _commit_brief(commit)
        info.update(
            {
                "treeSha": commit.tree.decode("ascii"),
                "message": _text(commit.message)[:MESSAGE_LENGTH_MAX],
                "authorEmail": _person(commit.author)[1],
                "committerName": _person(commit.committer)[0],
                "committerEmail": _person(commit.committer)[1],
                "parentShaList": [parent.decode("ascii") for parent in commit.parents],
            }
        )
        return info
    finally:
        repo.close()


def commit_tree_zip(dir_repo, sha, path_zip):
    """the files of a commit as one zip, each at its path, and their list.
    two extractions of one commit give the same bytes: the files are in the
    order of their paths and dated by the commit. a link keeps its target as
    its content and its mode; a submodule has no content in this repository
    and is only listed. returns { fileList: [{ path, size, kind }], fileCount, size }."""
    from dulwich.object_store import iter_tree_contents
    from dulwich.repo import Repo

    repo = Repo(dir_repo)
    try:
        commit = repo[sha.encode("ascii")]
        time_zip = _zip_time(commit.commit_time)
        file_list = []
        size_total = 0
        entry_list = sorted(iter_tree_contents(repo.object_store, commit.tree), key=lambda entry: entry.path)
        with zipfile.ZipFile(path_zip, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zip_file:
            for entry in entry_list:
                path = entry.path.decode("utf-8", "replace")
                if entry.mode == MODE_SUBMODULE:
                    file_list.append({"path": path, "size": 0, "kind": FILE_KIND_SUBMODULE})
                    continue
                data = repo[entry.sha].data
                info = zipfile.ZipInfo(path, time_zip)
                info.compress_type = zipfile.ZIP_DEFLATED
                # the mode of the file (a link, an executable) in the unix part of the entry
                info.external_attr = (entry.mode & 0xFFFF) << 16
                zip_file.writestr(info, data)
                size_total += len(data)
                file_list.append(
                    {
                        "path": path,
                        "size": len(data),
                        "kind": FILE_KIND_LINK if stat.S_IFMT(entry.mode) == MODE_LINK else FILE_KIND_FILE,
                    }
                )
        return {"fileList": file_list, "fileCount": len(file_list), "size": size_total}
    finally:
        repo.close()


# -------------------------------------------------------------------- pieces


def _text(data):
    return data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data or "")


def _person(data):
    """b'Name <email>' -> (name, email)."""
    text = _text(data)
    match = re.match(r"^(.*?)\s*<([^>]*)>\s*$", text)
    return (match.group(1), match.group(2)) if match else (text, "")


def _commit_brief(commit):
    """the short form of a commit: enough to pick it from a list. the time is
    unix ms with the zone of its author in minutes."""
    message = _text(commit.message)
    return {
        "sha": commit.id.decode("ascii"),
        "summary": message.strip().split("\n")[0][:SUMMARY_LENGTH_MAX],
        "authorName": _person(commit.author)[0],
        "time": int(commit.author_time) * 1000,
        "timeZoneMin": int(commit.author_timezone) // 60,
    }


def _zip_time(time_sec):
    from datetime import datetime, timezone

    time_value = datetime.fromtimestamp(int(time_sec), timezone.utc)
    time_tuple = (time_value.year, time_value.month, time_value.day, time_value.hour, time_value.minute, time_value.second)
    return max(time_tuple, ZIP_TIME_MIN)
