"""2 つの版の `src/` を比べ、中身の変わった関数・メソッドか、変えた行に入る変異を mutmut の名前で出す。

CI の `mutation` ジョブが、PR で足した・変えた行に入る変異だけを流すのに使う（テンプレート ADR 0012）。
関数を選ぶのが 1 段目、その関数の変異のうち元の行が足した・変えた行に入るものを選ぶのが 2 段目（`--mutants`）。
足した・変えた行は、base と head の同じ名前の関数どうしの行を突き合わせて決める。
見るのは mutmut が変異を入れる範囲と同じで、モジュール直下の関数と、モジュール直下のクラスのメソッド
（関数の中の関数は外側の関数の一部として比べる。クラスの中のクラスと `if` / `try` の中の定義は見ない）。
構文木で比べるので、コメント・空行・整形だけの変更と、行がずれただけの関数は出ない。
引数・デコレーター・docstring の変更は出る。

使い方:
    python tools/changed_functions.py --base ../base/src --head src
    python tools/changed_functions.py --base ../base/src --head src --mutants mutants
"""

import argparse
import ast
import difflib
import json
import sys
from pathlib import Path

_FUNC = ast.FunctionDef | ast.AsyncFunctionDef


def definitions(path: Path) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """1 つのファイルの、mutmut が変異を入れる範囲の関数・メソッドの定義を読む。

    Args:
        path: `.py` ファイル。無い・構文エラーで読めないときは、関数が 1 つも無いものとして扱う。

    Returns:
        mutmut の名前（`x_<関数>` か `xǁ<クラス>ǁ<メソッド>`）から、その定義の構文木への対応。
    """
    try:
        tree = ast.parse(path.read_bytes())
    except (SyntaxError, ValueError, OSError):
        return {}
    found: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in tree.body:
        if isinstance(node, _FUNC):
            found[f"x_{node.name}"] = node
        elif isinstance(node, ast.ClassDef):
            for method in node.body:
                if isinstance(method, _FUNC):
                    found[f"xǁ{node.name}ǁ{method.name}"] = method
    return found


def functions(path: Path) -> dict[str, str]:
    """1 つのファイルの関数・メソッドを、構文木の文字列で読む。

    Args:
        path: `.py` ファイル。無い・構文エラーで読めないときは、関数が 1 つも無いものとして扱う。

    Returns:
        mutmut の名前から、その定義の構文木の文字列（`ast.dump`）への対応。
    """
    return {key: ast.dump(node) for key, node in definitions(path).items()}


def _module(path: Path, root: Path) -> str:
    """`root` の下のファイルの、mutmut の名前に使うモジュール名（`__init__.py` はパッケージの名前）。"""
    return ".".join(path.relative_to(root).with_suffix("").parts).removesuffix(".__init__")


def changed(base: Path, head: Path) -> list[str]:
    """`head` にあって、`base` に無いか中身が違う関数・メソッドを並べる。

    Args:
        base: 変更前の `src/`。無ければ、すべての関数が増えたものとして扱う。
        head: 変更後の `src/`。

    Returns:
        `<モジュール>.x_<関数>` か `<モジュール>.xǁ<クラス>ǁ<メソッド>` の形の名前。
        後ろに `__mutmut_*` を付けると、その関数の変異だけに合うパターンになる。
    """
    names: list[str] = []
    for path in sorted(head.rglob("*.py")):
        module = _module(path, head)
        old = functions(base / path.relative_to(head))
        names += [
            f"{module}.{key}" for key, dump in functions(path).items() if old.get(key) != dump
        ]
    return names


def _lines(
    path: Path, node: ast.FunctionDef | ast.AsyncFunctionDef | None
) -> tuple[int, list[bytes]]:
    """定義の最初の行（デコレーターを含む）の番号と、定義の行を返す。`node` が無ければ `(1, [])`。"""
    if node is None:
        return 1, []
    first = min([node.lineno] + [d.lineno for d in node.decorator_list])
    # str の splitlines は改ページ（\x0c）などでも切り、mutmut や ast と行番号がずれる。bytes は改行でだけ切る
    return first, path.read_bytes().splitlines()[first - 1 : node.end_lineno]


def added_lines(before: list[bytes], after: list[bytes]) -> set[int]:
    """`after` の行のうち、`before` から足した・変えた行の位置（0 から数える）を返す。

    Args:
        before: 変更前の行。
        after: 変更後の行。
    """
    # autojunk を切らないと、空行のように何度も出る行を突き合わせから外し、変えていない行まで変えた行に数える
    opcodes = difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
    return {j for tag, _, _, j1, j2 in opcodes if tag != "equal" for j in range(j1, j2)}


def changed_mutants(base: Path, head: Path, mutants: Path) -> list[str]:
    """中身を変えた関数の変異のうち、壊す元の行が足した・変えた行に入るものを並べる。

    Args:
        base: 変更前の `src/`。
        head: 変更後の `src/`。mutmut の `source_paths` と同じ書き方（`src`）で渡す。
        mutants: mutmut が変異を書き出したディレクトリ。`mutmut run` で先に作っておく。
            変異ごとの元の位置は `<mutants>/<head のファイル>.meta` の `source_span_by_key`
            （mutmut 3.9.0 から。ファイルの行番号で、関数の中での番号ではない）から読む。

    Returns:
        `<モジュール>.x_<関数>__mutmut_N` の形の変異の名前。`mutmut run` にそのまま渡せる。
    """
    wanted = set(changed(base, head))
    names: list[str] = []
    read = 0
    for path in sorted(head.rglob("*.py")):
        meta = mutants / f"{path}.meta"
        if not meta.exists():
            continue
        read += 1
        old_path = base / path.relative_to(head)
        old_defs = definitions(old_path)
        lines: set[int] = set()
        # 同じ名前の関数どうしで突き合わせる。ファイル全体で比べると、消した別の関数の同じ文字列の行と組まれ、変えた行を見落とす
        for key, node in definitions(path).items():
            if f"{_module(path, head)}.{key}" in wanted:
                first, new = _lines(path, node)
                _, old = _lines(old_path, old_defs.get(key))
                lines |= {first + j for j in added_lines(old, new)}
        spans = json.loads(meta.read_text(encoding="utf-8"))["source_span_by_key"]
        names += [
            name
            for name, (start, _, end, _) in spans.items()
            if name.rpartition("__mutmut_")[0] in wanted and lines & set(range(start, end + 1))
        ]
    # mutmut は変異を入れるファイルには関数が無くても .meta を書く。1 つも無いのは、head の渡し方か mutmut の置き場所が違うとき
    if wanted and not read:
        raise FileNotFoundError(
            f"{mutants} に {head} のファイルの .meta が 1 つも無い（先に mutmut run を流し、--head は source_paths と同じ書き方で渡す）"
        )
    return names


def main(argv: list[str] | None = None) -> int:
    """コマンドラインから呼び、変わった関数か変異の名前を 1 行に 1 つずつ標準出力に書く。

    Args:
        argv: コマンドライン引数。`None` なら `sys.argv` を使う。

    Returns:
        終了コード（常に 0）。
    """
    parser = argparse.ArgumentParser(
        description="2 つの版の src から、中身の変わった関数か変えた行に入る変異を mutmut の名前で出す。"
    )
    parser.add_argument("--base", type=Path, required=True, help="変更前の src ディレクトリ")
    parser.add_argument("--head", type=Path, required=True, help="変更後の src ディレクトリ")
    parser.add_argument(
        "--mutants",
        type=Path,
        help="mutmut の mutants ディレクトリ。渡すと、関数ではなく変えた行に入る変異の名前を出す",
    )
    args = parser.parse_args(argv)
    if args.mutants is None:
        names = changed(args.base, args.head)
    else:
        names = changed_mutants(args.base, args.head, args.mutants)
    sys.stdout.writelines(f"{name}\n" for name in names)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
