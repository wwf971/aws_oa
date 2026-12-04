# publish the doc page of the drive (the doc page of the deployment, made for the build in a
# generated/run-* of the package by site_page.py and removed after) as the GitHub Pages of this
# repository (aws_oa): built by react-doc into one html file,
# placed on the branch gh-pages as its only commit. each publish replaces the
# branch, so the history of the repository keeps no old builds (one is ~7 MB).
#
#   python3 publish_gh_pages.py                     build the doc page of the deployment and push it
#   python3 publish_gh_pages.py --page DIR          another doc page folder
#   python3 publish_gh_pages.py --pages-enable      also turn GitHub Pages on (gh-pages, /),
#                                                   by the gh cli, when it is off
#
# the page is the same as the site of ensure_frontend.py --site: it signs in inside
# the page and reaches the services over CORS, so it works from any origin. what it
# carries of the deployment (the user pool id, the urls of the apis) is what any
# copy of the page shows its readers; nothing secret is in it.
#
# not an aws change: a build and a git push (the remote of this repository).

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from config_gen import config_load, react_doc_dir_get  # noqa: E402
from site_page import site_page_made  # noqa: E402

BRANCH = "gh-pages"


def run(argument_list, cwd=None, is_output=False):
    print("  $ " + " ".join(argument_list))
    result = subprocess.run(argument_list, cwd=cwd, check=True, stdout=subprocess.PIPE if is_output else None, universal_newlines=True)
    return (result.stdout or "").strip() if is_output else ""


def page_build(path_cli, dir_page, path_out):
    print(f"building {dir_page} (react-doc build)...")
    run(["node", str(path_cli), "build", str(dir_page), "--out", str(path_out)])


def main():
    parser = argparse.ArgumentParser(description="publish the doc page of the drive to the gh-pages branch")
    parser.add_argument("--page", help="a doc page folder (default: the doc page of the deployment, made for the build)")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--pages-enable", action="store_true")
    args = parser.parse_args()
    if args.page and not (Path(args.page).resolve() / ".doc-page").exists():
        raise SystemExit(f"{args.page} is no doc page")
    dir_repo = Path(run(["git", "rev-parse", "--show-toplevel"], cwd=DIR_SELF, is_output=True))
    url_remote = run(["git", "remote", "get-url", args.remote], cwd=dir_repo, is_output=True)
    path_cli = react_doc_dir_get(config_load()) / "main" / "frontend" / "cli" / "doc-cli.js"
    dir_temp = Path(tempfile.mkdtemp(prefix="asset-gh-pages-"))
    try:
        if args.page:
            page_build(path_cli, Path(args.page).resolve(), dir_temp / "page.html")
        else:
            with site_page_made() as dir_page:
                page_build(path_cli, dir_page, dir_temp / "page.html")
        dir_branch = dir_temp / "branch"
        dir_branch.mkdir()
        shutil.copyfile(dir_temp / "page.html", dir_branch / "index.html")
        # a path GitHub Pages does not know answers 404.html: the same page, which reads where it is
        shutil.copyfile(dir_temp / "page.html", dir_branch / "404.html")
        (dir_branch / ".nojekyll").write_text("")
        source = run(["git", "log", "-1", "--format=%h"], cwd=dir_repo, is_output=True)
        run(["git", "init", "-q", "-b", BRANCH], cwd=dir_branch)
        run(["git", "add", "-A"], cwd=dir_branch)
        run(["git", "commit", "-q", "-m", f"publish the drive page (built from {source})"], cwd=dir_branch)
        run(["git", "push", "--force", url_remote, f"{BRANCH}:{BRANCH}"], cwd=dir_branch)
    finally:
        shutil.rmtree(dir_temp, ignore_errors=True)
    if args.pages_enable:
        # owner/name, from git@github.com:owner/name(.git) or https://github.com/owner/name(.git)
        slug = url_remote.split("github.com")[-1].lstrip(":/")
        slug = slug[:-4] if slug.endswith(".git") else slug
        # GitHub may turn Pages on by itself when a branch gh-pages first appears: "already enabled" is fine
        made = subprocess.run(["gh", "api", "-X", "POST", f"repos/{slug}/pages", "-f", f"source[branch]={BRANCH}", "-f", "source[path]=/"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        if made.returncode != 0 and "already enabled" not in made.stdout:
            raise SystemExit(f"GitHub Pages was not turned on: {made.stdout.strip()}")
        print(f"GitHub Pages: https://{slug.split('/')[0]}.github.io/{slug.split('/')[1]}/")
    print("published")


if __name__ == "__main__":
    main()
