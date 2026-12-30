"""Small auditable editorial authority file. A mention is not a collaboration."""

import re
import unicodedata
from collections import defaultdict

# Aliases are literal. Require token boundaries for Latin aliases, including GU.
VOCAB = {
    "person": [
        "Francesco Risso|フランチェスコ・リッソ|フランチェスコ リッソ",
        "Kiko Kostadinov|キコ・コスタディノフ",
        "Shai Gilgeous-Alexander|Gilgeous-Alexander|谢伊·吉尔杰斯-亚历山大",
        "MF DOOM|MFDOOM",
        "Pharrell Williams|Pharrell|法瑞尔",
        "Virgil Abloh|维吉尔·阿布洛",
        "Hiroshi Fujiwara|藤原ヒロシ|藤原浩",
        "Nigo|長尾智明",
        "Tinker Hatfield",
        "Rei Kawakubo|川久保玲",
        "Junya Watanabe|渡辺淳弥|渡边淳弥",
        "Chitose Abe|阿部千登勢",
        "Yohji Yamamoto|山本耀司",
        "Issey Miyake|三宅一生",
        "Martin Margiela|马丁·马吉拉",
        "Tadao Ando|安藤忠雄",
        "Dieter Rams",
        "Eames|伊姆斯",
        "Ayumu Hirano|平野歩夢|平野步梦",
        "Jamie Reid|ジェイミー・リード",
        "Vivienne Westwood|ヴィヴィアン・ウエストウッド|薇薇安·韦斯特伍德",
        "Malcolm McLaren|マルコム・マクラーレン",
        "Kaws",
        "Takashi Murakami|村上隆",
        "Keith Haring|凯斯·哈林",
        "Piet Mondrian|蒙德里安",
        "Andy Warhol|安迪·沃霍尔|安迪沃荷",
        "Jean-Michel Basquiat|巴斯奎特",
    ],
    "brand": [
        "PUMA|PUMAs|プーマ|彪马|彪馬",
        "JJJJound",
        "Nike|Nikes|ナイキ|耐克|耐吉",
        "adidas|アディダス|阿迪达斯",
        "Converse|コンバース|匡威",
        "Converse Tokyo|コンバース トウキョウ",
        "ASICS|アシックス|亚瑟士|亞瑟士",
        "GU|ジーユー",
        "UNIQLO|ユニクロ|优衣库|優衣庫",
        "Marni|マルニ",
        "New Balance|ニューバランス|新百伦",
        "Vans|ヴァンズ|万斯",
        "BAPE|A Bathing Ape|ア ベイシング エイプ|猿人头",
        "Supreme|シュプリーム",
        "Stüssy|stussy",
        "Palace Skateboards",
        "Oakley|オークリー",
        "Kith",
        "Carhartt|Carhartt WIP",
        "Dickies|ディッキーズ",
        "Levi's|Levis|リーバイス",
        "Timberland|ティンバーランド",
        "Ralph Lauren",
        "Dr. Martens|Dr Martens|ドクターマーチン",
        "PORTER|吉田カバン",
        "BEAMS|ビームス",
        "BEAMS DESIGN",
        "Jil Sander|ジル サンダー",
        "The North Face|北面|ザ・ノース・フェイス",
        "Patagonia|パタゴニア",
        "Salomon|サロモン",
        "GORE-TEX|Goretex",
        "Snow Peak|スノーピーク",
        "NANGA|ナンガ",
        "sacai",
        "Comme des Garçons|Comme des Garcons|コム デ ギャルソン",
        "Y-3",
        "Yeezy",
        "Louis Vuitton|ルイ・ヴィトン|ルイ·ヴィトン|ルイヴィトン|路易威登",
        "Loewe|ロエベ|罗意威",
        "Hermès|Hermes|爱马仕|愛馬仕|エルメス",
        "Prada|プラダ",
        "Bottega Veneta",
        "Balenciaga",
        "Chanel|シャネル",
        "Gucci|グッチ",
        "Dior|ディオール",
        "Givenchy|ジバンシィ|纪梵希",
        "Maison Margiela|Margiela|马吉拉|馬吉拉",
        "Miu Miu",
        "Stone Island",
        "Rolex|劳力士|勞力士",
        "Timex|タイメックス",
        "Casio|カシオ",
        "Fender|フェンダー",
        "New Era|ニューエラ",
        "XLARGE|エクストララージ",
        "NEEDLES|ニードルズ",
        "MUSINSA|ムシンサ",
        "MOTHERHOUSE|マザーハウス",
        "LAH|エル・エー・エイチ",
        "+diana|プラスダイアナ",
        "APPLEBUM",
        "Rocotte|ロコッテ",
        "Another Office",
        "Urban Research|アーバンリサーチ",
        "HUMAN MADE|ヒューマンメイド",
        "fragment design|フラグメントデザイン",
        "GELATO PIQUE",
        "MoMA|Museum of Modern Art|ニューヨーク近代美術館",
        "Herman Miller",
        "Vitra",
        "USM Haller|USMハラー",
        "Braun",
        "Muji|無印良品|无印良品",
        "Sony|ソニー",
        "Sanrio|サンリオ|三丽鸥",
        "BE@RBRICK|Bearbrick|ベアブリック",
    ],
    "series": [
        "iPod",
        "Walkman|ウォークマン",
        "Bow Wow Wow|バウワウワウ",
        "Sex Pistols|セックス・ピストルズ",
        "Speedcat|スピードキャット",
        "Mostro|モストロ",
        "PUMA Suede|プーマ スウェード",
        "Shai 001|Shai 1|Shai-001",
        "Shai 002|Shai 2|Shai-002",
        "Converse Weapon|Weapon Ox",
        "ASICS NOVALIS|NOVALIS",
        "GEL-KAYANO|GEL KAYANO|ゲルカヤノ",
        "GEL-BURZ|GEL BURZ",
        "Air Force 1|Air Force One|AF1|エア フォース 1",
        "Nike SB",
        "Air Max|エア マックス",
        "Air Jordan 1|Air Jordan I|AJ1",
        "Air Jordan 4|Air Jordan IV|AJ4",
        "Tabi|足袋",
        "G-Shock|Gショック",
        "Nintendo Switch",
        "Vitra Panton|Panton Chair",
        "Converse All Star|Chuck Taylor|Chuck 70",
        "Samba OG|adidas Samba",
        "Stan Smith",
        "Hello Kitty|ハローキティ|凯蒂猫",
        "Godzilla|ゴジラ|哥斯拉",
        "Shaun the Sheep|小羊肖恩|ひつじのショーン",
        "Dragon Ball|ドラゴンボール|龙珠",
        "Pokémon|Pokemon|ポケモン",
    ],
    "motif": [
        "折叠椅|folding chair|折りたたみ椅子",
        "磁带|录音带|cassette tape|cassette players|cassette player|磁带机|カセットテープ",
        "生肖羊|ひつじ年|羊年|金羊|干支「羊|Zodiac Sign: Sheep|Year of the Sheep|Year of the Ram|Year of the Goat",
        "绒毛|ボア素材|エコファー|人造毛|faux fur",
        "金银丝工艺|フィリグリー|filigree|金线细工|金線細工",
        "羊角|羊の角|ram's horn|ram horns",
        "羊纹样|sheep|ひつじ|公羊|royal ram|小羊",
        "面具|mask|マスク",
        "隐藏口袋|hidden pocket|隠しポケット",
        "分趾|split-toe|分趾鞋|tabi-toed",
        "玩具变家具|toy furniture|玩具家具",
        "购物车|shopping cart|shopping trolley",
        "单色|monochrome|モノクローム",
        "波点|polka dot|polka-dotted|水玉模様",
        "褶裥|pleats|プリーツ",
        "复刻|reissue|復刻",
        "足下拉链|zip-up sneaker|zippered sneaker",
        "和服|kimono|着物",
        "物理按键|physical controls|physical buttons",
        "耳机|headphones|ヘッドホン",
    ],
    "context": [
        "滑板|skateboarding|skateboard|skateboards|skate shoe|スケートボード",
        "篮球|basketball|バスケットボール|籃球",
        "高尔夫|golf|ゴルフ",
        "足球|football|soccer|サッカー",
        "跑步|running|ランニング|runner",
        "冲浪|surfing|サーフィン",
        "珠宝|jewelry|jewellery|ジュエリー|首饰",
        "鞋履|sneaker|sneakers|スニーカー|球鞋|运动鞋|鞋履|footwear",
        "戒指|リング|silver ring|gold ring",
        "夹克|jacket|ジャケット|外套",
        "帽衫|hoodie|hoodies|连帽衫",
        "腕表|wristwatch|watch|腕時計",
        "手袋|handbag|ハンドバッグ|包袋|purse|shoulder bag|腋下包",
        "牛仔|denim|jeans|デニム",
        "家具|furniture|家具设计",
        "椅子|chair|chairs|stool|凳子|椅子设计|チェア",
        "灯具|lamp|lighting|照明|燈具",
        "音乐播放器|music player|mp3 player",
        "唱片|vinyl|レコード",
        "书店|bookstore|bookshop|書店",
    ],
}


def fold(text):
    return unicodedata.normalize("NFKC", text or "").casefold().replace("’", "'").replace("‑", "-")


ALIASES = defaultdict(list)
for category, rows in VOCAB.items():
    for row in rows:
        token = row.split("|")[0]
        for name in set(row.split("|")):
            ALIASES[fold(name)].append((token, category))

# Prefer longer aliases. Explicit parent mentions below avoid losing PUMA in PUMA Suede.
# Avoid interpreting
# "GU" inside GRIGU or "Nike" inside a URL. Alias text is evidence, not prose.
PATTERN = re.compile(
    "|".join(
        re.escape(name) + (r"(?![a-z0-9])" if re.search("[a-z0-9]$", name) else "")
        for name in sorted(ALIASES, key=lambda s: (-len(s), s))
    )
)
PARENTS = {
    "PUMA Suede": "PUMA",
    "ASICS NOVALIS": "ASICS",
    "Converse Weapon": "Converse",
    "Converse All Star": "Converse",
    "Nike SB": "Nike",
    "Samba OG": "adidas",
    "BEAMS DESIGN": "BEAMS",
    "Converse Tokyo": "Converse",
}
SHORT = (
    ("Kiko Kostadinov", r"\bkiko\b", r"\basics\b|novalis|アシックス"),
    ("Shai Gilgeous-Alexander", r"\bshai\b", r"\b(converse|nike|basketball|sneaker|00[12])\b"),
)


def mentions(fields):
    result = {}
    for field, raw in fields:
        text = fold(raw)[:700]
        for match in PATTERN.finditer(text):
            if (
                match.start()
                and re.match("[a-z0-9]", match[0])
                and re.match("[a-z0-9]", text[match.start() - 1])
            ):
                continue
            for term, kind in ALIASES[match[0]]:
                if (
                    term == "戒指"
                    and match[0] == "リング"
                    and re.search(r"[ァ-ヺー]$", text[: match.start()])
                    and not re.search(
                        r"ペア|シルバー|ゴールド|ダイヤ|ピンキー|ジュエリー", text[: match.start()]
                    )
                ):
                    continue
                if term == "New Era" and not re.search(
                    r"caps?|hats?|59fifty|9forty|9fifty|fitted|mlb|帽|ニューエラ|ヤンキース|\bx new era\b",
                    text,
                ):
                    continue
                result.setdefault(term, (kind, match[0], field))
                if term in PARENTS:
                    result.setdefault(PARENTS[term], ("brand", match[0], field))
        if re.search(r"\bcassettes?\b", text) and re.search(
            r"\b(album|mixtape|music|audio|songs|players?|cds)\b", text
        ):
            result.setdefault("磁带", ("motif", "cassette + audio context", field))
        for term, short, context in SHORT:
            m = re.search(short, text)
            if m and re.search(context, text):
                result.setdefault(term, ("person", m[0], field))
        if ("干支" in text and re.search(r"羊|ひつじ|未年", text)) or "羊年" in text:
            result.setdefault(
                "生肖羊", ("motif", "干支 + 羊/ひつじ" if "干支" in text else "羊年", field)
            )
        if (
            field == "sku"
            and re.fullmatch(r"[a-z0-9][a-z0-9-]{3,26}", text)
            and re.search(r"\d", text)
        ):
            result[text.upper()] = ("sku", text, field)
    return result
