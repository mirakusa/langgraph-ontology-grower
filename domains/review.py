"""保存済みの原文を表示するための分野別ラベル。推論用の設定・版には含めない。"""

LABELS = {
    "hiyari": dict(
        name="ヒヤリハット",
        actual="発生",
        questions={
            "BEFORE": "{a}は{b}より前に起きますか？",
            "USES": "{a}で{b}を使いますか？",
            "THROUGH": "{a}で{b}を通過しますか？",
            "DRIVES": "{a}が{b}を運転しますか？",
            "CARRIES": "{a}が{b}を運びますか？",
        },
        title="title",
        fields={"title": "タイトル", "situation": "状況"},
        relations={
            "THROUGH": "通過先",
            "LOCATION": "場所",
            "USES": "使用",
            "PURPOSE": "目的",
            "BEFORE": "先行",
            "DRIVES": "運転",
            "CARRIES": "運搬",
        },
    ),
    "bird": dict(
        name="鳥類",
        actual="一般的な性質・行動の肯定",
        questions={"INHABITS": "{b}は{a}の生息地ですか？", "EATS": "{a}は{b}を食べますか？"},
        title="species",
        fields={"species": "種名", "description": "解説"},
        relations={"INHABITS": "生息環境", "EATS": "食物", "LOCATION": "場所"},
    ),
}
