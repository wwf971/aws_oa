# a small git repository made on this machine, shaped like a react-doc
# checkout: the main project, one package with components and a type, a doc
# page with a component of its own. the local test (test.py local) and the
# local server (local_serve.py) fetch it in the place of a url, so nothing
# of the network is needed. every name in it is made up.
#
#   repo_sample_make(dir_repo)   -> [sha of commit 1, sha of commit 2]
#
# commit 2 changes the package (a component more, one renamed in its
# manifest) so two parses of the repository differ, and holds a manifest that
# cannot be read, so a parse has a problem to report.

import os

FILE_BY_PATH_1 = {
    "README.md": "# sample\n",
    "main/config.yaml": "workspace:\n  dir: ..\ncompRegistry:\n  Tabs: common/Tabs\n  Note: common/Note\n  DocChart: sample-kit/Chart\n",
    "main/frontend/cli/doc-cli.js": "// the command line of the sample\n",
    "main/frontend/package.json": '{ "name": "@sample/react-doc", "version": "0.3.0", "description": "a sample main project" }\n',
    "built-in/type.yaml": (
        "version: 1\ntypeList:\n"
        "  - id: core.object\n    kind: object\n    label: Object\n"
        "  - id: core.collection\n    label: Collection\n    extendList: [core.object]\n"
        "  - id: frontend.object\n    label: Frontend object\n    extendList: [core.collection]\n"
        "  - id: core.file\n    extendList: [core.object]\n"
        "  - id: frontend.item\n    label: Data item\n    extendList: [core.file]\n"
        "  - id: core.relation\n    kind: relation\n    label: Relation\n"
    ),
    "built-in/service-template-infra/storage/w5f2xw18q2r--local-backup/service-template.yaml": (
        "templateId: w5f2xw18q2r\nname: local-backup\ndescription: backups in a local folder\nkind: infra\nversionId: w5h8m729fh0\n"
    ),
    "built-in/service-template-infra/storage/w5f2xw18q2r--local-backup/service.py": "expose = {}\n",
    "package/sample-kit/doc-package.yaml": "name: sample-kit\ndescription: charts and a board, for the sample\npackageDependList: []\n",
    "package/sample-kit/doc/README.md": "# sample-kit\n",
    "package/sample-kit/comp-mdx/chart/comp.yaml": (
        "compList:\n  - tagName: Chart\n    entry: ./chart-comp.js\n    export: ChartDefine\n"
        "  - tagName: ChartLegend\n    entry: ./chart-comp.js\n"
    ),
    "package/sample-kit/comp-mdx/chart/chart-comp.js": "export const ChartDefine = {};\nexport const ChartLegend = {};\n",
    "package/sample-kit/type.yaml": (
        "typeList:\n  - id: sample-kit.board\n    label: Board\n    description: cards on a board\n    icon: layout\n"
        "    kindList:\n      - { id: card, label: Card, content: { form: text, langList: [md] } }\n"
        "    partitionList:\n      - { id: main, label: Main, isDefault: true }\n"
        "    modeList:\n      - { id: board, label: Board, comp: Chart, isDefault: true }\n"
        "    portalList:\n      - { id: desk, label: Desk, comp: Chart }\n"
        "  - id: sample-kit.link\n    kind: relation\n    label: Link\n"
    ),
    "package/sample-kit/auth-kind.yaml": (
        "authKindList:\n  - id: sample-sign\n    label: Sample sign-in\n    typeId: sample-kit.board\n"
        "    module: { entry: ./comp-mdx/chart/chart-comp.js, export: ChartDefine }\n"
    ),
    "package/sample-kit/asset-storage-type.yaml": (
        "storageTypeList:\n  - id: sample-kit.remote\n    extends: remote\n    label: Sample storage\n"
        "    driver: { entry: ./comp-mdx/chart/chart-comp.js, export: ChartDefine }\n"
    ),
    "example_doc/index.md": "# example\n",
    "example_doc/.doc-page/entry.yaml": "docEntry:\n  title: Example pages\n",
    "example_doc/.doc-page/comp-mdx/comp.yaml": "tagName: DemoCounter\nid: specific/DemoCounter\nentry: ./DemoCounter.jsx\n",
    "example_doc/.doc-page/comp-mdx/DemoCounter.jsx": "export const DemoCounter = () => null;\n",
    "example_doc/.doc-page/type.yaml": "typeList:\n  - id: example.list\n    label: List\n    extendList: [sample-kit.board]\n",
}

FILE_BY_PATH_2 = {
    "package/sample-kit/comp-mdx/chart/comp.yaml": (
        "compList:\n  - tagName: Chart\n    entry: ./chart-comp.js\n    export: ChartDefineNext\n"
        "  - tagName: ChartAxis\n    entry: ./chart-comp.js\n"
    ),
    "package/sample-kit/comp-mdx/chart/chart-comp.js": "export const ChartDefineNext = {};\nexport const ChartAxis = {};\n",
    "package/sample-kit/comp-mdx/broken/comp.yaml": "compList: [unclosed\n",
}

AUTHOR = b"Sample Author <sample@example.com>"


def repo_sample_make(dir_repo):
    """the sample repository made in dir_repo (a folder that does not exist
    yet), with two commits on its branch main. returns their shas."""
    from dulwich import porcelain

    os.makedirs(dir_repo)
    repo = porcelain.init(dir_repo)
    sha_list = []
    for index, file_by_path in enumerate([FILE_BY_PATH_1, FILE_BY_PATH_2]):
        for path, text in file_by_path.items():
            path_abs = os.path.join(dir_repo, path)
            os.makedirs(os.path.dirname(path_abs), exist_ok=True)
            with open(path_abs, "w", encoding="utf-8") as f:
                f.write(text)
        porcelain.add(repo, [os.path.join(dir_repo, path) for path in file_by_path])
        sha = repo.do_commit(
            message=f"sample commit {index + 1}".encode("utf-8"), author=AUTHOR, committer=AUTHOR,
            commit_timestamp=1795000000 + index * 3600, commit_timezone=9 * 3600,
            author_timestamp=1795000000 + index * 3600, author_timezone=9 * 3600,
        )
        sha_list.append(sha.decode("ascii"))
    # the branch is main whatever the default of this machine
    head = repo.refs.read_ref(b"HEAD")
    if head != b"ref: refs/heads/main":
        branch_made = head[len(b"ref: "):]
        repo.refs[b"refs/heads/main"] = repo.head()
        repo.refs.set_symbolic_ref(b"HEAD", b"refs/heads/main")
        del repo.refs[branch_made]
    repo.close()
    return sha_list
