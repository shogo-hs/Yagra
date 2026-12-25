# ADR 0003: テンプレートを既存の Yagra に入れ、外す決まりを決める

- ステータス: 承認済み(accepted)
- 決定者: shogo-hs
- 関連: [ADR 0002](./0002-adopt-template-baseline.md)

## 1. 文脈

- Yagra は 2026-02-13 に、当時の python-project-template を GitHub の「Use this template」でコピーして作った。この形にはテンプレートの更新を取り込む仕組みが無く、CI・検査・エージェント向けの規約はその後それぞれ別に変わっていた。
- テンプレートは新しいプロジェクトを前提にしている。PyPI で配っている既存のライブラリに、そのままでは当てはまらない決まりがある。

## 2. 決定

テンプレート v1.6.1 を `copier copy --overwrite` で入れ、次の点だけ外す。

| 決まり | Yagra での扱い | 理由 |
| --- | --- | --- |
| Python 3.14 以上 | 3.12 以上のまま。`.python-version` と mypy も 3.12 にする | 3.12・3.13 の利用者が新しい版を入れられなくなる |
| コードと重複する文書を作らない | Studio の `docs/api/` を残す | HTTP API の利用者向けの文書で、手順書 api-spec-sync が使っている |
| docstring は日本語 | `src/` は英語のまま | Sphinx の英語の API 文書に載る |
| 層の依存の向き | `golden_test_runner` から `yagra`・`yagra.adapters.outbound` への 2 件を `ignored_imports` に載せる | 直すには `Yagra` クラスの移動が要る |
| 関数の複雑さは 10 まで | 既に超えている関数に `# noqa: C901` を付ける | まとめて分割すると、設定の取り込みと動作の変更が混ざる |

新しく書くコードには、テンプレートの検査をそのまま当てる。

## 3. 代替案と不採用理由

- 代替案A: テンプレートから新しく作り直し、コードを移す。
  - 不採用理由: git の履歴の追跡が切れ、公開中のライブラリを壊す危険が大きい。
- 代替案B: 違反が全部なくなるまで入れない。
  - 不採用理由: そのあいだ、新しい違反を止める検査が無いままになる。

## 4. 影響

- テンプレートの更新は `uvx copier update` で取り込める。上の表の箇所は、更新で衝突したら Yagra の側を残す。
- ビルドは hatchling から uv_build に変わる。wheel に入るファイルは変わらない。sdist からは `tests/`・`docs/`・`examples/` などが無くなり、`src/`・`README.md`・`LICENSE`・`pyproject.toml` だけになる。
- テストのカバレッジが 80% を下回ると CI が落ちるようになる。
- 手順書の正本は `.agents/skills/` になり、`.claude/skills/` は symlink になる。テンプレートと役割が重なる `python-uv-ci-setup` は消した。

## 5. フォローアップ

- `golden_test_runner` の逆向きの依存を無くす（`tasks/backlog.md` の 11・12）。
- `# noqa: C901` の付いた関数は、次に大きく直すときに分割する。
