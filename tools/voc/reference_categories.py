"""Universal 10-dimension open product VOC reference categories."""
VERSION = "universal-product-10-open-v1"
SOURCE = "internal:universal-product-10-open-v1"
SOURCE_BLOB_SHA = ""

REFERENCE_TAGS = (
    "核心功能与效果",
    "尺寸规格与适配",
    "材质与做工质量",
    "耐用性与可靠性",
    "安全与健康风险",
    "外观与结构设计",
    "易用性与使用体验",
    "清洁与维护保养",
    "价格与性价比",
    "包装与售后服务",
)

# Retained for reference / rollback if needed.
LEGACY_GITHUB_22_TAGS = (
    "人群_性别", "人群_年龄段", "人群_职业", "人群_购买角色", "场景_使用场景",
    "功能_满意度", "功能_具体功能", "质量_材质", "质量_做工", "质量_耐用性",
    "服务_发货速度", "服务_包装质量", "服务_客服响应", "服务_退换货", "服务_保修",
    "体验_舒适度", "体验_易用性", "体验_外观设计", "体验_价格感知",
    "市场_竞品对比", "市场_复购意愿", "情感_总体评价",
)


def policy():
    return {
        "version": VERSION,
        "source": SOURCE,
        "source_blob_sha": SOURCE_BLOB_SHA,
        "mode": "open_reference_categories_llm_subcategories",
        "categories": [
            {"name": tag, "dimension": tag, "source_tag": tag}
            for tag in REFERENCE_TAGS
        ],
    }


def metadata(name):
    match = next((tag for tag in REFERENCE_TAGS if name == tag), None)
    return {
        "category_origin": "universal_reference" if match else "llm_new",
        "reference_category_tag": match,
        "category_reference_version": VERSION,
    }


def prompt():
    return (
        "\n大类参考采用10维通用产品大类："
        + "、".join(REFERENCE_TAGS)
        + "。这些大类仅为开放参考，不是封闭枚举；"
          "先核对这些参考大类是否有原文观点，遇到品类专属大维度无法准确容纳时允许新增大类，不强塞核心功能或其他。"
          "小类由LLM按当前评论语义自主提取、命名和同义归并，不能用优质/一般/差等评分充当小类。"
          "正负共用大类和小类，差异留在极性、具体体验和条件中。"
          "人群、使用场景、竞品对比、复购意愿放在独立字段(user_object/scene/evidence_role)中，不混入产品大类；"
          "人群信息只用原文明示，不根据姓名、语气或购买产品推断；泛评可零方面，未提及的标签不必填满。\n"
    )
