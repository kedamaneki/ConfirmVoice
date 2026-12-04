"""Fictional, fixed recognition results for offline evaluation."""

SCENARIOS = {
    "boxes": {
        "title": "箱と集合時刻（架空データ）",
        "text": "青い箱を持ってきてください。赤い箱には触らないでください。集合は9時、いや、9時半に変更します。",
        "facts": [
            {"id": "F01", "slot": "行動・対象", "text": "青い箱を持ってきてください", "status": "active"},
            {"id": "F02", "slot": "禁止・対象", "text": "赤い箱には触らないでください", "status": "active"},
            {"id": "F03", "slot": "日時", "text": "9時", "status": "revised", "replaced_by": "F04"},
            {"id": "F04", "slot": "訂正・日時", "text": "9時半に変更します", "status": "active"},
        ],
    },
    "materials": {
        "title": "提出物と場所（架空データ）",
        "text": "金曜日の9時までに資料Aを2部、実習室へ提出してください。資料Bは提出しないでください。",
        "facts": [
            {"id": "F01", "slot": "日時", "text": "金曜日の9時までに", "status": "active"},
            {"id": "F02", "slot": "行動・対象・数量・場所", "text": "資料Aを2部、実習室へ提出してください", "status": "active"},
            {"id": "F03", "slot": "禁止・対象", "text": "資料Bは提出しないでください", "status": "active"},
        ],
    },
}
