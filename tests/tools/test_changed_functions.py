"""tools/changed_functions.py が、中身の変わった関数・メソッドだけを mutmut の名前で出すことを確かめる。"""

import json
from pathlib import Path

import pytest
from tools import changed_functions


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


BASE = {
    "app/__init__.py": "def top() -> int:\n    return 1\n",
    "app/order.py": (
        "def keep() -> int:\n    return 1\n\n\n"
        "def body() -> int:\n    return 1\n\n\n"
        "def args() -> int:\n    return 1\n\n\n"
        "def gone() -> int:\n    return 1\n\n\n"
        "def outer() -> int:\n    def inner() -> int:\n        return 1\n\n    return inner()\n\n\n"
        "class Order:\n"
        "    def keep(self) -> int:\n        return 1\n\n"
        "    def body(self) -> int:\n        return 1\n\n"
        "    class Line:\n        def qty(self) -> int:\n            return 1\n"
    ),
}
HEAD = {
    "app/__init__.py": "def top() -> int:\n    return 2\n",
    "app/order.py": (
        "# コメントと空行を足しても、keep は変わっていない\n\n\n"
        "def keep() -> int:\n    return 1  # 行がずれただけ\n\n\n"
        "def body() -> int:\n    return 2\n\n\n"
        "def args(rate: int = 1) -> int:\n    return 1\n\n\n"
        "def outer() -> int:\n    def inner() -> int:\n        return 2\n\n    return inner()\n\n\n"
        "async def added() -> int:\n    return 1\n\n\n"
        "class Order:\n"
        "    def keep(self) -> int:\n        return 1\n\n"
        "    def body(self) -> int:\n        return 2\n\n"
        "    @staticmethod\n    def added() -> int:\n        return 1\n\n"
        "    class Line:\n        def qty(self) -> int:\n            return 2\n"
    ),
    "app/new.py": "def first() -> int:\n    return 1\n",
    "app/broken.py": "def (:\n",
}


def test_changed_lists_only_functions_whose_tree_differs(tmp_path: Path) -> None:
    base = _write(tmp_path / "base", BASE)
    head = _write(tmp_path / "head", HEAD)

    assert changed_functions.changed(base, head) == [
        "app.x_top",  # __init__.py はパッケージの名前になる
        "app.new.x_first",  # base に無いファイル
        "app.order.x_body",
        "app.order.x_args",  # 引数だけの変更
        "app.order.x_outer",  # 中の関数の変更は、外側の関数の変更になる
        "app.order.x_added",
        "app.order.xǁOrderǁbody",
        "app.order.xǁOrderǁadded",
    ]
    assert changed_functions.changed(head, head) == []
    assert changed_functions.changed(tmp_path / "missing", _write(tmp_path / "one", BASE)) == [
        "app.x_top",
        "app.order.x_keep",
        "app.order.x_body",
        "app.order.x_args",
        "app.order.x_gone",
        "app.order.x_outer",
        "app.order.xǁOrderǁkeep",
        "app.order.xǁOrderǁbody",
    ]


def test_main_prints_one_name_per_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _write(tmp_path / "base", {"app/a.py": "def f() -> int:\n    return 1\n"})
    head = _write(
        tmp_path / "head",
        {"app/a.py": "def f() -> int:\n    return 2\n\n\ndef g() -> int:\n    return 1\n"},
    )

    assert changed_functions.main(["--base", str(base), "--head", str(head)]) == 0
    assert capsys.readouterr().out == "app.a.x_f\napp.a.x_g\n"


def test_added_lines_counts_added_and_replaced_lines_of_the_new_side() -> None:
    old = [b"a", b"", b"b", b"", b"c"]

    assert changed_functions.added_lines(old, [b"a", b"", b"B", b"", b"c", b"d"]) == {2, 5}
    assert changed_functions.added_lines(old, old) == set()
    assert changed_functions.added_lines([], [b"a", b"b"]) == {0, 1}


def test_changed_mutants_keeps_only_mutants_on_added_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    old = (
        "# 改ページ（\x0c）は行の区切りに数えない\n"  # 1
        "def f(limit: int, count: int = 1) -> int:\n"  # 2
        "    if count > limit:\n"  # 3
        '        raise ValueError("over")\n'  # 4
        "    return limit - count\n"  # 5
        "\n\n"
        "def g() -> int:\n"  # 8
        "    return 1\n"  # 9
    )
    _write(tmp_path / "base", {"app/a.py": old})
    _write(tmp_path / "src", {"app/a.py": old.replace("limit - count", "max(limit - count, 0)")})
    # mutmut 3.9.0 の meta の形。値は [始まりの行, 列, 終わりの行, 列]
    spans = {
        "app.a.x_f__mutmut_1": [2, 30, 2, 31],  # 変えていない行の既定値
        "app.a.x_f__mutmut_2": [4, 25, 4, 31],  # 変えていない行の文言
        "app.a.x_f__mutmut_3": [5, 15, 5, 28],  # 変えた行
        "app.a.x_f__mutmut_4": [3, 7, 5, 3],  # 変えた行にかかる、複数行の変異
        "app.a.x_g__mutmut_1": [9, 11, 9, 12],  # 中身を変えていない関数
    }
    # b.py: step の 2 行目を変え、同じ文字列の行を持つ bump を消す。ファイル全体で比べると、変えた行が bump の行と組まれて見落とす
    _write(
        tmp_path / "base",
        {
            "app/b.py": "def step(x: int) -> int:\n    return x - 1\n\n\ndef bump(x: int) -> int:\n    return x + 1\n"
        },
    )
    _write(tmp_path / "src", {"app/b.py": "def step(x: int) -> int:\n    return x + 1\n"})
    for name, value in {"a": spans, "b": {"app.b.x_step__mutmut_1": [2, 11, 2, 16]}}.items():
        meta = tmp_path / f"mutants/src/app/{name}.py.meta"
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({"source_span_by_key": value}), encoding="utf-8")

    assert changed_functions.changed_mutants(Path("base"), Path("src"), Path("mutants")) == [
        "app.a.x_f__mutmut_3",
        "app.a.x_f__mutmut_4",
        "app.b.x_step__mutmut_1",
    ]
    # 変異の無いファイル（meta が無い）は飛ばす
    _write(tmp_path / "src", {"app/c.py": "def h() -> int:\n    return 1\n"})
    assert changed_functions.main(["--base", "base", "--head", "src", "--mutants", "mutants"]) == 0
    assert (
        capsys.readouterr().out
        == "app.a.x_f__mutmut_3\napp.a.x_f__mutmut_4\napp.b.x_step__mutmut_1\n"
    )
    # 変えた関数があるのに .meta を 1 つも読めないときは、0 個と言わずに止まる
    with pytest.raises(FileNotFoundError):
        changed_functions.changed_mutants(Path("base"), Path("src"), Path("elsewhere"))
