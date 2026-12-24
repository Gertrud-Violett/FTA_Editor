"""
Server-side message localization for the fta_web API.

Scope, deliberately bounded
---------------------------
Only the error messages a user *reads in a toast* are translated here -- the
capability and permission failures (``AI_NOT_CONFIGURED``, ``PATH_REJECTED``,
``RENDERER_UNAVAILABLE`` ...). Field-validation messages that interpolate
context ("Parent node 'root_5' not found") are left in English: they carry a
node id or a path that is the actionable part, they are developer-facing, and
templating each of ~60 call sites 1:1 would be a large, risky change this late
for little user-facing gain.

How it is applied
-----------------
Route code keeps raising English ``ApiError``. Every ``ApiError`` handler --
the app-level one in ``app.py`` and the per-blueprint ones in ``routes/*`` --
goes through :func:`errors.api_error_response`, which calls
:func:`localize_error` with :func:`request_language`: if the request asks for
Japanese *and* the error's ``code`` has a Japanese entry below, the ``message``
is swapped. The ``code`` and ``detail`` fields are never touched -- ``code`` is
machine-readable, and ``detail`` holds the ids and paths a user needs verbatim.

Language selection
------------------
``?lang=ja`` wins if present; otherwise the first language tag in
``Accept-Language`` that we support; otherwise English.
"""
from __future__ import annotations

from typing import Dict, Optional

try:  # normal package import
    from . import config
except ImportError:  # fallback: fta_web/ itself on sys.path
    import config  # type: ignore[no-redef]


#: code -> {lang -> message}. A code absent here, or present without the
#: requested language, falls through to whatever the route raised (English).
_MESSAGES: Dict[str, Dict[str, str]] = {
    "AI_NOT_CONFIGURED": {
        "ja": "AIアシスタントが設定されていません。AI設定でプロバイダーとAPIキーを追加してください。",
    },
    "AI_DOCUMENT_CHANGED": {
        "ja": (
            "AIが更新版を作成している間に解析が変更された（編集・元に戻す・別のファイルを開く など）ため、"
            "更新は適用されず、何も変更されていません。もう一度「FTA更新」を実行してください。"
        ),
    },
    # POST /api/grid/paste: the document changed since the grid was drawn. The same
    # words as the Grid tab's own summary (static/js/i18n/grid.js, grid.summary.stale).
    "STALE_REVISION": {
        "ja": "解析が変更されました。もう一度貼り付けてください",
    },
    # POST /api/whatif answers the same code for the same cause, but the user's next step is
    # different (the factors go back to 1). Picked by the route, see :func:`_route_key`;
    # ``detail`` stays ``{revision, documentSerial}``.
    "STALE_REVISION:whatif": {
        "ja": "解析が変更されました。倍率を 1 に戻して、もう一度操作してください",
    },
    "AI_REPLY_TRUNCATED": {
        "ja": (
            "AI の返答が出力の上限で途中で切れたため、更新後のツリーが不完全です。"
            "何も変更されていません。出力上限の大きいモデルを選ぶか、小さいツリーで試してください。"
        ),
    },
    "AI_UPDATE_EXPIRED": {
        "ja": (
            "その更新はもう保留されていません（適用済み・破棄済み、または新しい更新に置き換えられました）。"
            "何も変更されていません。もう一度「FTA更新」を実行してください。"
        ),
    },
    "RENDERER_UNAVAILABLE": {
        "ja": (
            "この操作にはシステムにインストールされたGraphvizが必要です。"
            "graphviz.org からインストールして再起動すると、自動的に使用されます。"
            "図はブラウザ内でも描画されているため、画面表示には影響ありません。"
        ),
    },
    # "<code>:<detail.reason>": Graphviz is installed but the render failed.
    "RENDERER_UNAVAILABLE:render_failed": {
        "ja": (
            "Graphvizで図を描画できませんでした。"
            "ブラウザ内の描画は引き続き使用できます。"
        ),
    },
    "RENDERER_UNAVAILABLE:timeout": {
        "ja": (
            "Graphvizの描画が制限時間内に終わりませんでした。ツリーが大きすぎる可能性があります。"
            "ブラウザ内の描画は引き続き使用できます。"
        ),
    },
    "EXPORT_UNAVAILABLE": {
        "ja": (
            "Excelエクスポートには 'openpyxl' パッケージが必要ですが、"
            "このマシンにはインストールされていません。"
            "'pip install openpyxl' を実行してエディターを再起動してください。"
            "JSONとXMLのエクスポートには必要ありません。"
        ),
    },
    # Keyed "<code>:<detail.format>" -- consulted before the bare code, so one
    # error code can carry a format-specific message (see localize_error).
    "EXPORT_UNAVAILABLE:docx": {
        "ja": (
            "DOCXレポートには 'python-docx' パッケージが必要ですが、"
            "このマシンにはインストールされていません。"
            "'uv sync --inexact --extra report' を実行してエディターを再起動してください。"
        ),
    },
    # "<code>:<detail.reason>" -- the export ran and failed (routes/files.py);
    # the bare code's text is about a missing openpyxl.
    "EXPORT_UNAVAILABLE:build_failed": {
        "ja": (
            "エクスポートファイルを作成できませんでした。"
            "ドキュメントに書き出せない文字や値が含まれている可能性があります。"
        ),
    },
    # "<code>:<detail.format>:<detail.feature>" -- the FMEA import reads .xlsx
    # through openpyxl too, but it is not an Excel *export*.
    "EXPORT_UNAVAILABLE:xlsx:fmea": {
        "ja": (
            ".xlsx形式のFMEAシートの読み込みには 'openpyxl' パッケージが必要ですが、"
            "このマシンにはインストールされていません。"
            "'pip install openpyxl' を実行してエディターを再起動するか、"
            "シートを .csv で保存してそちらを取り込んでください。"
        ),
    },
    # "<code>:<detail.reason>" -- a λ column is mapped but no unit was given.
    "INVALID_FIELD:lambda_unit_missing": {
        "ja": "λの列の単位が指定されていません（lambdaUnit: h、y、FIT、FPMHのいずれか）。単位は推測しません。",
    },
    "MODE_UNSUPPORTED": {
        "ja": "この解析はFTAモードでのみ使用できます。ETAモードでは利用できません。",
    },
    "BUSY": {
        "ja": "不確かさ解析はすでに実行中です。完了してから再度実行してください。",
    },
    "ANALYSIS_TOO_LARGE": {
        "ja": "解析対象が大きすぎるため計算を中止しました。カットセットの上限を下げるか、ツリーを簡略化してください。",
    },
    # "<code>:<detail.reason>"
    "ANALYSIS_TOO_LARGE:kofn": {
        "ja": (
            "投票ゲート（k/n）の組み合わせが多すぎて展開できません。"
            "入力数を減らすか、ゲートを分割してください。"
        ),
    },
    "ANALYSIS_TOO_LARGE:time": {
        "ja": (
            "カットセット計算が制限時間を超えました。"
            "最大次数や最大件数を下げるか、カットオフを大きくしてください。"
        ),
    },
    "NOT_IMPLEMENTED": {
        "ja": "この機能はまだ実装されていません。",
    },
    "PATH_REJECTED": {
        "ja": "指定されたパスは許可されたフォルダーの外にあるか、無効です。",
    },
    # "<code>:<detail.reason>" -- the OS refused the write (routes/files.py).
    "PATH_REJECTED:unwritable": {
        "ja": (
            "そのファイルには保存できません（書き込み権限がないか、名前が長すぎます）。"
            "別の場所か名前を選んでください。"
        ),
    },
    # "<code>:<detail.reason>" -- the file exists but cannot be read (held by another
    # program, no permission) and the other refusals the general text does not fit.
    "PATH_REJECTED:unreadable": {
        "ja": (
            "そのファイルまたはフォルダーは読み取れません"
            "（他のプログラムが使用中か、読み取り権限がないか、名前が無効または長すぎます）。"
        ),
    },
    "PATH_REJECTED:not_found": {
        "ja": "そのファイルまたはフォルダーは見つかりません。",
    },
    "PATH_REJECTED:not_a_file": {
        "ja": "指定されたパスはファイルではありません。",
    },
    "PATH_REJECTED:not_a_directory": {
        "ja": "指定されたパスはフォルダーとして使用できません。",
    },
    "PATH_REJECTED:parent_missing": {
        "ja": "保存先のフォルダーが見つかりません。",
    },
    "PATH_REJECTED:too_large": {
        "ja": "ファイルが大きすぎるため、開けません。",
    },
    "PATH_REJECTED:extension": {
        "ja": "このファイルの種類は、ここでは使用できません。",
    },
    "PATH_REJECTED:root_unavailable": {
        "ja": "許可されたフォルダーが使用できません。正しい --root を指定して、エディターを再起動してください。",
    },
    # "<code>:<detail.reason>" -- a path into the editor's own folder (settings,
    # saved AI key, recovery copies).
    "PATH_REJECTED:reserved": {
        "ja": (
            "そのフォルダーはエディターが設定・保存済みのAIキー・復旧用コピーを保管する場所です。"
            "ここから解析を開いたり、ここへ保存したりすることはできません。別の場所を選んでください。"
        ),
    },
    # POST /api/file/save-as: the file exists and the request did not say to replace it.
    "FILE_EXISTS": {
        "ja": "同じ名前のファイルが既にあります。置き換えるか、別の名前を選んでください。何も変更されていません。",
    },
    "NO_CURRENT_PATH": {
        "ja": "この分析はまだ保存されていません。「名前を付けて保存」を使用してください。",
    },
    "UNSAVED_CHANGES": {
        "ja": "保存されていない変更があります。続行すると失われます。",
    },
    "ROOT_PROTECTED": {
        "ja": "ルートノードは削除・移動できません。",
    },
    "CYCLE_REJECTED": {
        "ja": "その移動はツリーに循環を作成するため実行できません。",
    },
    "NOTHING_TO_UNDO": {
        "ja": "元に戻す操作はありません。",
    },
    "NOTHING_TO_REDO": {
        "ja": "やり直す操作はありません。",
    },
    "FORBIDDEN": {
        "ja": "セッショントークンがないか無効です。ターミナルからアプリを再起動してください。",
    },
    # "<code>:<detail.reason>" -- the Host/Origin checks (security.py).
    "FORBIDDEN:host_not_allowed": {
        "ja": "このアドレスからのリクエストは許可されていません。ターミナルに表示されたURLで開いてください。",
    },
    "FORBIDDEN:origin_not_allowed": {
        "ja": "他のページからのリクエストは許可されていません。",
    },
    "NOT_FOUND": {
        "ja": "そのエンドポイントは存在しません。",
    },
    "METHOD_NOT_ALLOWED": {
        "ja": "このエンドポイントでは許可されていないメソッドです。",
    },
    "PAYLOAD_TOO_LARGE": {
        "ja": "リクエスト本文がサイズ上限を超えています。",
    },
    "INTERNAL_ERROR": {
        "ja": "サーバー内部エラーが発生しました。サーバーログを確認してください。",
    },
}


def _parse_accept_language(header: str) -> list:
    """Ordered list of language tags from an Accept-Language header, best first.

    Quality values are honoured for ordering; malformed parts are skipped
    rather than raising -- this runs in an error path and must not add a
    second failure.
    """
    parsed = []
    for part in header.split(","):
        part = part.strip()
        if not part:
            continue
        tag, _, params = part.partition(";")
        q = 1.0
        if params.strip().startswith("q="):
            try:
                q = float(params.strip()[2:])
            except ValueError:
                q = 0.0
        tag = tag.strip().lower()
        if tag:
            parsed.append((q, tag))
    parsed.sort(key=lambda t: t[0], reverse=True)
    return [tag for _q, tag in parsed]


def resolve_language(
    lang_param: Optional[str], accept_language: Optional[str]
) -> str:
    """Pick a supported language. ``?lang=`` wins, then Accept-Language, then en."""
    supported = set(config.SUPPORTED_LANGUAGES)

    if lang_param:
        candidate = lang_param.strip().lower()
        if candidate in supported:
            return candidate
        # "ja-JP" -> "ja"
        if candidate.split("-")[0] in supported:
            return candidate.split("-")[0]

    for tag in _parse_accept_language(accept_language or ""):
        if tag in supported:
            return tag
        if tag.split("-")[0] in supported:
            return tag.split("-")[0]

    return config.DEFAULT_LANGUAGE


def request_language() -> str:
    """The language to answer the current request's errors in. Never raises.

    Safe to call outside a request context too (it then answers the default):
    this runs in error paths, which must not add a second failure.
    """
    try:
        from flask import request

        return resolve_language(
            request.args.get("lang"), request.headers.get("Accept-Language")
        )
    except Exception:
        return config.DEFAULT_LANGUAGE


def _route_key() -> Optional[str]:
    """The name of the API route being answered, for the codes whose text depends on it
    (``"whatif"`` for ``POST /api/whatif``), else None. Never raises; None outside a request."""
    try:
        from flask import request

        if request.path.rstrip("/") == "/api/whatif":
            return "whatif"
    except Exception:
        pass
    return None


def localize_message(code: str, message: str, language: str) -> str:
    """Swap ``message`` for its localized form when one exists; else unchanged."""
    if language == config.DEFAULT_LANGUAGE:
        return message
    return _MESSAGES.get(code, {}).get(language, message)


def localize_error(payload: dict, language: str) -> dict:
    """Localize the ``message`` inside an ``{"ok": false, "error": {...}}`` body.

    Returns a new dict; the input is not mutated. ``code`` and ``detail`` are
    passed through untouched.
    """
    error = payload.get("error")
    if not isinstance(error, dict) or "code" not in error:
        return payload
    localized = dict(error)
    code = error["code"]
    detail = error.get("detail")
    if isinstance(detail, dict) and language != config.DEFAULT_LANGUAGE:
        # Most specific first: code:format:feature, code:format, code:reason.
        fmt = detail.get("format")
        feature = detail.get("feature")
        reason = detail.get("reason")
        candidates = []
        route = _route_key()
        if route:
            candidates.append("%s:%s" % (code, route))
        if isinstance(fmt, str) and isinstance(feature, str):
            candidates.append("%s:%s:%s" % (code, fmt, feature))
        if isinstance(fmt, str):
            candidates.append("%s:%s" % (code, fmt))
        if isinstance(reason, str) and reason:
            candidates.append("%s:%s" % (code, reason))
        for specific in candidates:
            if language in _MESSAGES.get(specific, {}):
                code = specific
                break
    localized["message"] = localize_message(
        code, error.get("message", ""), language
    )
    out = dict(payload)
    out["error"] = localized
    return out
