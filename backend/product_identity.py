
"""统一商品目录及经验描述的轻量一致性检查。"""
import re
import unicodedata

PRODUCT_ALIASES = {
    "down": ("羽绒服", "羽绒衣", "羽绒外套", "羽绒"),
    "trench": ("风衣", "雨衣式风衣"),
    "sunscreen": ("防晒服", "防晒衣", "防晒外套"),
    "knit": ("针织衫", "针织衣", "针织", "毛衣"),
    "denim": ("牛仔裤", "牛仔长裤", "牛仔短裤", "丹宁裤"),
    "shell": ("轻薄外套", "薄款外套", "薄外套", "防泼水外套", "冲锋衣"),
}
SKU_CATEGORIES = dict(zip(("SKU-DOWN", "SKU-TRENCH", "SKU-SUN", "SKU-KNIT", "SKU-DENIM", "SKU-SHELL"), PRODUCT_ALIASES))
LABELS = {key: aliases[0] for key, aliases in PRODUCT_ALIASES.items()}
PARENTS = {
    "外套": {"down", "trench", "sunscreen", "shell"},
    "裤子": {"denim"}, "长裤": {"denim"}, "短裤": {"denim"},
    "冬装": {"down", "knit"}, "上衣": {"down", "trench", "sunscreen", "knit", "shell"},
}
NOT_TARGET = re.compile(r"(?:排除|不含|剔除|避开|不处理|不销售|不卖|不做|不对|不是|不是给)(?:全部|指定|新款|旧款)?$")
EXCLUDES = re.compile(r"^(?:均|都)?(?:不参加|不适用|不参与|不打折|不促销|不优惠|除外)")


def _mentions(text, words):
    if not text:
        return False
    normalized = unicodedata.normalize("NFKC", text).replace(" ", "")
    for word in words:
        for match in re.finditer(re.escape(word), normalized, flags=re.I):
            if not NOT_TARGET.search(normalized[:match.start()]) and not EXCLUDES.match(normalized[match.end():]):
                return True
    return False


def categories(text):
    """先找到下位商品。只有上位描述时，结果仅用于判断明确冲突。"""
    precise = {key for key, aliases in PRODUCT_ALIASES.items() if _mentions(text, aliases)}
    precise.update(key for sku, key in SKU_CATEGORIES.items() if _mentions(text, (sku,)))
    broad = {kind for word, choices in PARENTS.items() if _mentions(text, (word,)) for kind in choices}
    return precise, broad


def binding(experience):
    """返回已核实绑定与明确冲突。仅凭手选编码或宽泛品类不能建立历史关联。"""
    context = experience.business_context
    if not context or not (context.product_id or context.category_id):
        return False, []
    chosen = SKU_CATEGORIES.get(context.product_id) or context.category_id
    if context.product_id and context.category_id and chosen != context.category_id:
        return False, ["标准商品与标准品类不一致。"]
    described, broad = categories(experience.product)
    action, action_broad = categories(experience.action)
    issues = []
    for label, exact, general in (("商品描述", described, broad), ("经营动作", action, action_broad)):
        candidates = exact or general
        if candidates and chosen not in candidates:
            observed = "、".join(LABELS[item] for item in sorted(candidates))
            issues.append(f"{label}涉及{observed}，与所选标准商品或品类「{LABELS[chosen]}」冲突。")
    recognized = described or action
    if described and action:
        recognized = described & action
    return not issues and bool(context.product_id) and recognized == {chosen}, issues
