from pathlib import Path
import hashlib
import json
from datetime import datetime
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "outputs"
WORK = ROOT / "work" / "product_discovery_report_20261015"
OUT.mkdir(exist_ok=True)
WORK.mkdir(parents=True, exist_ok=True)
TITLE = "产品功能与产品线发现及VOC分析改造报告"
FILE = OUT / (TITLE + "_20261015.docx")

SOURCES = [
    ("S01", "steps/step15_category_report.py", "初步市场分析与新老品字段"),
    ("S02", "steps/step16_attribute_annotation.py", "属性规格抽取与确认"),
    ("S03", "steps/step17_attr_annotation.py", "属性标注与词表准备"),
    ("S04", "steps/step18_standardization.py", "标准化与来源交付"),
    ("S05", "steps/step19_voc.py", "VOC流程入口"),
    ("S06", "tools/voc/annotate.py", "逐条标注与标签归一"),
    ("S07", "tools/voc/taxonomy.py", "属性角色问题场景词表"),
    ("S08", "tools/voc/report.py", "VOC聚合与14表报告"),
    ("S09", "tools/voc/scoring.py", "正负证据分级"),
    ("S10", "agent/crews/agents.py", "现有报告角色与工具绑定"),
    ("S11", "agent/tools/artifact_tools.py", "已有取数函数"),
    ("S12", "agent/context/category_context.py", "报告上下文与属性频次"),
    ("S13", "agent/crews/report_crew.py", "现有报告执行入口"),
    ("S14", "docs/Agent工作流系统架构与前端设计方案-V2.1.md", "多任务Agent架构提案"),
]

# Each page is a coherent reading unit; tables compare parallel items only.
PAGES = [
("执行摘要", [
("p", "现有自动化流程已具备市场数据整理、产品属性提取与标准化，以及好评和差评的基础分析能力。当前缺口在于：尚未把功能供给、消费者需求、市场表现和新老品证据连接起来，形成可审阅的新功能机会与产品线规划。"),
("p", "本报告建议保留现有采集、标注和VOC基础，新增产品机会发现模块，并将VOC从单一评论标签扩展为证据片段、使用情境、结果和需求。最终交付应能回答该保留什么、优先修复什么、尝试什么新功能，以及是否需要不同定位的产品。"),
("table", ["决策问题", "核查结论", "建议动作"], [
["能否发现新功能", "已有属性数据，缺少完整的新颖性和机会判断", "增加功能图谱及新功能候选识别"],
["能否发现产品线", "已有品牌和新老品统计，未形成产品家族与定位矩阵", "按场景与功能组合形成产品线候选"],
["好评分析够不够", "已有价值角色及得分，仍需细化收益与购买动机", "区分动机、体验、取舍、推荐与复购"],
["痛点分析够不够", "已有问题和优先级，根因和验证动作仍较通用", "补充触发条件、后果、机制假设及验收"]
], [1.13, 2.63, 2.94]),
("h2", "报告范围"),
("p", "报告面向产品负责人和开发者，基于源码及V2.1提案核查能力。未运行类目研究或核验业务工作簿，不包含真实市场结论。产品示例为设计示意，拟定函数尚未实现。源码证据索引附于末尾。")
]),
("现有流程已经具备的能力", [
("p", "现有代码形成了市场数据、属性数据和评论数据三类基础。它们可以作为机会分析输入，但每类产物的存在并不等于机会判断已完成。[S01–S09]"),
("table", ["环节", "现有实现", "对产品发现的作用与边界"], [
["市场分析 步骤15", "品牌、量额价、新老品、关键词与门禁", "提供市场背景；尚缺功能组合与细分市场联合比较"],
["属性规格 步骤16", "从标题、五点、参数和变体信息抽取规格", "定义可比较维度；不是自动创新识别"],
["属性标注 步骤17", "多次标注、证据及视觉补充、词表准备", "建立变体功能证据；仍需处理缺失和跨变体边界"],
["标准化 步骤18", "受控词表、语义归并与来源交付", "为跨产品比较提供一致口径"],
["VOC 步骤19", "采集、去重、标注、正负聚合及14表报告", "提供价值、问题和机会线索；受分类与样本限制"],
["报告Agent", "研究员、关键词、市场与负责人协作", "能读取已有指标；当前工具绑定缺少完整VOC与产品线专用入口"]
], [1.13, 2.55, 3.02]),
("h2", "当前真正缺少的连接"),
("p", "需要把一条需求对应到具体场景、产品家族、变体功能和评论证据，再结合可比较的销售与价格背景判断验证价值。目前未见把这条链路完整实现的专用节点与工具契约。[S10–S13]"),
("p", "品牌全线产品矩阵还需要完整品牌目录。仅凭某一目标类目内的样本，可以描述该类目内的功能和定位覆盖，不能直接声称已经还原品牌全部产品线。")
]),
("代码核查发现的主要差距", [
("p", "以下为静态代码发现，不等于已量化其在具体类目中的影响。应先修正会丢失新问题或混淆证据的环节，再扩展产品规划输出。"),
("table", ["证据", "当前实现", "影响及改造要求"], [
["S06 第53至56行", "一条标注主要返回一个attribute和一个issue", "长评论多诉求可能压缩；按片段保留多个属性和正负证据"],
["S06 第69行", "送入模型的正文截取前900字符", "后段故障或条件可能漏读；长文分段并保留偏移位置"],
["S06 第26行 S07", "问题场景清单固定，清单外归其他", "类目新问题可能被吸收；保留原标签并建立候选层"],
["S07 第42至60行", "问题与场景含滤芯、净化、猫砂盆等具体类目词", "跨类目适用性需修订，不能直接作为所有类目词典"],
["S08 第53至65行", "主要按4至5星及1至3星人群聚合", "保留星级分母，同时独立聚合文本极性及混合证据"],
["S08 第109至120行", "趋势T取中性值3，根因填待人工确认", "不是趋势检测或具体根因分析；显式显示数据不足"],
["S08 第350至378行", "机会动作按象限生成，验证文案部分通用", "需改为类目与问题对应的工程方案和测试条件"]
], [1.2, 2.42, 3.08]),
("p", "另外，当前已定义正向购买原因、收益、推荐和复购等角色，但尚需将已完成复购与复购意向分开。当前报告Agent的工具清单未接入专门的VOC证据读取能力，不能仅修改提示词就假定完成跨数据综合。[S07、S10、S11]")
]),
("新功能应从哪些证据中发现", [
("p", "功能发现分成四类结果：市场已有而自身未覆盖的功能、新的功能组合、可测量的参数或体验提升，以及尚未充分满足的需求。每类结果都要说明相对于什么基线属于新。[S02–S04]"),
("table", ["发现路径", "必须比较的证据", "应输出的结果"], [
["竞品供给扫描", "产品形态、结构、功能、参数、变体与证据", "功能图谱、组合分层、未明确覆盖和候选差异"],
["新老品及版本比较", "同类产品的型号关系、上架信息、历史快照和月份", "新增、增强、取消的功能及升级信号"],
["用户需求挖掘", "明确场景、期望结果、失败后果与替代方式", "需求卡、现有方案不足和待验证解决方式"],
["市场交叉验证", "匹配形态及价格层的量额价、功能与VOC", "具备多类证据支持的机会候选及局限"]
], [1.25, 2.7, 2.75]),
("h2", "避免把缺失和共现当成机会"),
("p", "未披露某功能不代表没有该功能。功能覆盖应至少区分有、无、未明确；缺失列和未抓取版本必须保留。功能多的产品销量高，也不足以证明增加这些功能就能提高销量。"),
("p", "新老品字段属于横截面线索。需要同一型号家族或历史快照支持，才能讨论具体迭代；只有一次月度数据时，报告应写新老品差异或升级信号，不能写持续增长趋势。"),
("h2", "需求到功能的转换"),
("p", "先明确用户想完成的结果，再列出现有机制和缺口，最后生成多个解决方式。用户说容量不足，可能需要更大容量，也可能需要更方便补充或更清楚的余量提示，不能直接把原话转换成一个确定规格。")
]),
("产品线如何从功能和场景中形成", [
("p", "产品线应说明不同产品分别服务谁、解决什么问题及如何相互区分。颜色和装饰变化通常是变体，不能自动视为新的产品线。产品家族也不应仅由平台父ASIN机械决定。"),
("table", ["分析层次", "处理方法", "判断输出"], [
["产品家族", "结合型号、核心结构、用途与功能组合；父子体作身份参考", "哪些是真正不同方案，哪些只是规格或外观变体"],
["用户与场景", "用评论明确场景和Listing适配范围建立分组", "哪些需求可以共用产品，哪些需求存在冲突"],
["功能配置", "比较必需、差异化及低感知功能与参数", "各款应保留、增加、简化或取消什么"],
["市场位置", "对照形态、容量等可比条件下的量额价", "不同配置所处价格位置及竞争覆盖"],
["产品线关系", "检查定位重叠、升级理由、配件通用与复杂度", "是否补空白、是否互相替代、是否值得单独立项"]
], [1.15, 3.03, 2.52]),
("h2", "产品线候选矩阵"),
("p", "每款候选记录目标场景、核心结果、基础功能、差异化功能、关键参数、价格假设、对应竞品和证据、互相替代风险，以及下一步验证。价格是假设时应清楚标识，不凭评论情绪推断支付意愿。"),
("p", "基础款、特定高强度场景款、连接或远程能力款可以作为思考方式，不能预设所有类目都需要三级产品线。只有需求和配置差异足以支持独立方案时才建议拆款。"),
("p", "如月销额和销量口径一致，可计算销量加权平均价格作为市场描述。销售额不是利润；没有成本、退货和服务成本时，不输出毛利或确定的商业回报。")
]),
("好评中需要挖掘的产品价值", [
("p", "好评分析需要明确用户为什么选择、使用后得到什么、相较旧方案改善在哪里，以及愿意接受什么限制。模糊赞美保留原文，但不强行分配到具体功能。[S06、S07]"),
("table", ["证据类别", "需要提取什么", "可支持的产品决策"], [
["明确购买原因", "评论明确表达选择或购买的原因及对象", "购买动机假设与卖点验证"],
["实际使用收益", "功能在具体场景产生的可描述结果", "必须保留的价值与测试指标"],
["超出预期", "用户明确指出的意外收益或惊喜", "可放大的体验差异"],
["替代方案胜出", "与旧产品或替代方式比较的具体改善", "竞品对标与差异化依据"],
["推荐与复购", "推荐对象、已完成复购及复购意向分开", "价值持续性与场景扩展线索"],
["有条件的好评", "称赞同时提到的限制、妥协和补救", "使用边界和产品线拆分信号"],
["长期使用认可", "明确持续时间、频率和后续补充反馈", "可靠性假设；不能替代可靠性测试"]
], [1.25, 2.65, 2.8]),
("h2", "好评必须保留的上下文"),
("p", "每段证据绑定reviewId、可归属的变体或型号、时间、场景、原文和取舍。推荐他人不等于他人已下单，计划再买不等于完成复购；因故障替换旧机而再次购买也不能单独证明耐用。"),
("p", "正向频次只能表明采集评论中的关注程度。实际收益不能自动等于购买原因，频繁被赞也不等于独家优势或销量原因，仍需竞品功能与市场数据支持。")
]),
("痛点中需要挖掘的未满足需求", [
("p", "痛点分析应追踪问题如何发生、造成什么结果以及用户如何补救。单独输出噪音大、清洁难或易损坏，尚不足以指导设计和测试。"),
("table", ["分析字段", "要回答的问题", "证据要求"], [
["使用情境", "谁在什么环境、任务和使用环节遇到问题", "仅填原文明示信息，缺失标未明确"],
["期望与实际", "本来要得到什么，实际发生什么", "两者分别保留证据，不补写期望"],
["触发条件", "何种频率、材料、尺寸或操作下发生", "区分单次事件、重复事件与泛化判断"],
["结果与严重度", "是否妨碍核心任务、增加负担或出现危险", "观察事实与用户推断分开"],
["补救与替代", "用户花了什么时间、金钱或额外操作", "金额与耗时只在明确描述时提取"],
["机制与根因", "可能哪个环节造成问题，尚缺什么验证", "输出假设及反证，不宣称已确诊"],
["方案与验收", "修复设计、补功能、说明适配还是服务处理", "指定测试工况，目标由基线和需求确定"]
], [1.2, 2.87, 2.63]),
("h2", "优先级与安全"),
("p", "优先级综合证据数量、跨产品覆盖、后果、任务阻断、可信危险机制和验证可行性。低频但严重的安全线索应单独审查；传闻与第三方警告不能计作已经确认的事故。不能用一个总分替代这些依据。"),
("p", "按星级定向采样后的问题占比，不是全体购买者故障率。应同时保留星级分层统计和文本正负证据；高星中的抱怨、低星中的肯定以及中评中的混合体验都要进入相应证据层。")
]),
("正负证据如何转为产品动作", [
("p", "对同一属性，先保证讨论的是相同定义、适用场景和版本，再比较正负证据。不同样本分母下的比例差不能解释为满意度；现有象限可以作为筛选线索，不能直接替代产品决策。[S08]"),
("table", ["证据模式", "需要进一步判断", "建议动作类型"], [
["价值认可明确且反证较少", "是否跨场景成立，是否有独家供给证据", "保留体验和量产一致性；按证据强化表达"],
["同一功能同时被赞和被批评", "是否由人群、场景、参数或版本差异造成", "分场景优化、提供选择，必要时拆分配置"],
["问题集中且影响核心任务", "是质量失效、性能不足还是适用范围不清", "优先整改并进行针对性测试"],
["讨论较少或证据不清", "是低感知、样本覆盖不足还是功能未披露", "补证据后判断简化或保留，不能直接删除"]
], [1.7, 2.55, 2.45]),
("h2", "机会优先级需要两种证据"),
("p", "第一种是需求证据，说明用户确实遇到某类问题或认可某类收益。第二种是供给与市场证据，说明现有产品覆盖、配置位置和可比较表现。只有评论时，应输出需求或功能假设，不给出已经成立的市场机会。"),
("h2", "产品决策的四类出口"),
("p", "保留并强化已有价值；整改已有功能；探索新的功能或功能组合；针对相互冲突的场景形成产品线候选。也允许得出暂不立项、需要补充证据的结果。"),
("p", "安全、证据不足和业务不可行可以成为明确限制。需求频次、市场覆盖与工程成本不能随意相乘生成看似精确的收益预测。")
]),
("功能机会卡与验证示例", [
("p", "以下以自动喂食器为虚构场景展示记录方式。不存在真实评论引用、销量、需求比例或测试结果，不应据此立项。"),
("table", ["字段", "设计示例"], [
["机会名称", "减少特定干粮和环境条件下的出粮中断"],
["目标情境", "示例假设为无人值守喂食，真实场景需由评论或研究确认"],
["需求陈述", "用户希望按计划完成喂食，并能识别和处理未完成情况"],
["需求证据", "正式记录reviewId、原文片段、变体、日期及正反证；此处未提供"],
["供给比较", "检查同类出粮结构、适配范围、检测与补救机制；此处尚未比较"],
["候选方案", "结构防堵、适配范围提示、出粮检测与告警；作为多方案假设"],
["需要保留的价值", "清洁便利、日常操作与成本等须用真实正向证据确认"],
["验证方法", "比较不同颗粒和环境条件，记录中断、恢复、误报和清洁操作"],
["指标与目标", "先建立基线，再定义可接受中断率、误报、恢复时间和清洁要求"],
["产品线含义", "若特定场景有独立需求和成本条件，再评估单独配置；目前待验证"]
], [1.28, 5.42]),
("h2", "机会卡的最低交付条件"),
("p", "正式机会卡必须具备可追溯需求证据、对应产品与场景、现有方案差距、候选机制、反证或风险、验证计划和当前状态。允许保留待验证，但不能把示例、推断或缺失数据填写为已证实事实。")
]),
("Agent工作流应新增的分析契约", [
("p", "建议在A5属性结果后建立供给图谱，在A6 VOC后连接需求，随后由A7生成机会与产品线，再由A8审核。保持现有八个业务Agent，通过子节点与注册工具补齐，不依赖只修改角色提示词。[S14]"),
("table", ["建议函数", "输入与返回", "实现状态"], [
["build_feature_catalog", "变体属性和证据 → 功能目录与未知覆盖", "新增"],
["compare_feature_cohorts", "可比产品分组和期间 → 功能差异与局限", "新增"],
["extract_review_evidence", "完整评论与归属 → 多片段正负证据", "扩展现有标注"],
["discover_unmet_needs", "证据片段、场景 → 需求卡及反证", "新增"],
["link_needs_to_features", "需求和供给图谱 → 已满足与缺口映射", "新增"],
["build_opportunity_cards", "缺口与市场背景 → 机会卡和验证计划", "新增"],
["propose_product_lines", "机会、产品家族与场景 → 定位矩阵", "新增"],
["audit_product_claims", "结论、证据、计算 → 审核问题与状态", "新增"]
], [2.0, 3.77, .93]),
("p", "这些名称是拟定工具契约，不是代码中已完成的def。执行工具还需统一输入schema、产物声明、异常、幂等键和费用记录；先封装已有能力，再实现新增分析。"),
("h2", "多任务约束"),
("p", "各函数接收task_context，其中包含run_id、workspace_id、输入manifest和版本。结果与证据写到本任务工作区。同类目不同任务可以引用同一只读快照，不能共享可变词表和输出。跨任务比较必须显式登记输入版本。并行调度与资源规则继续按V2.1实施。")
]),
("实施顺序与业务验收", [
("table", ["阶段", "主要工作", "完成条件"], [
["第一阶段 修正证据层", "完整评论分段、文本极性、多标签、动态类目候选、角色区分", "原文位置可回查；混合情绪保留；未知不强归类"],
["第二阶段 建立比较层", "功能目录、家族识别、覆盖率分母、新老品与可比分组", "每个标签有变体证据；未知单列；不能把相关性写成因果"],
["第三阶段 形成机会层", "需求卡、供需映射、机会卡、产品线与验证计划", "每条建议有证据、反证、状态和下一验证动作"],
["第四阶段 接入工作流", "节点、工具注册、前端证据与任务隔离", "恢复不重复付费；跨任务不串数据；确认版本一致"]
], [1.5, 2.7, 2.5]),
("h2", "建议的正式交付包"),
("p", "功能图谱与产品家族明细；好评价值及明确购买原因；负面问题、条件与后果；需求卡与供需映射；功能机会卡；产品线定位矩阵；研发验证清单；来源、样本范围及审核记录。"),
("p", "每一份交付标明对象、市场、期间、数据来源、范围、缺失、去重与归属口径。分析标签可多选时披露总占比可能超过100%，同一评论在同一主题中仍需去重。"),
("h2", "优先验证的结果"),
("p", "建立跨类目复核样本，覆盖长评论、混合情绪、星文冲突、变体归属不明、类别外新问题和复购意向。记录证据误配、漏提、无依据推断与其他类比例，作为改造基线。"),
("p", "现阶段不承诺准确率和效率提升比例，也不把更多输出页数当作分析质量。质量应以证据可复核、需求不遗漏、建议可验证和产品决策边界清晰为标准。")
]),
("证据索引与审阅边界", [
("p", "本报告证据为当前工作区静态代码，未运行采集或分析任务。源码能证明某入口、字段或规则存在，不能证明其在所有真实数据和异常条件下有效。本报告不替代代码测试或类目研究。"),
("table", ["索引", "源码位置", "本报告引用范围"], [
["S01", "steps/step15_category_report.py", "市场结构与新老品基础"],
["S02 S03 S04", "steps/step16_attribute_annotation.py\nstep17_attr_annotation.py\nstep18_standardization.py", "规格、标注、词表和标准化"],
["S05", "steps/step19_voc.py", "VOC流程入口"],
["S06", "tools/voc/annotate.py:26,53–69,200–263", "字段、截取、归一规则"],
["S07", "tools/voc/taxonomy.py:18–60", "正向角色与固定词表"],
["S08", "tools/voc/report.py:48–145,267–383", "聚合、根因、趋势与建议"],
["S09", "tools/voc/scoring.py", "证据优先级规则"],
["S10 S11 S12 S13", "agent/crews/agents.py\nagent/tools/artifact_tools.py\nagent/context/category_context.py\nagent/crews/report_crew.py", "角色、工具和报告接口"],
["S14", "docs/Agent工作流系统架构与前端设计方案-V2.1.md", "框架、前端及多任务设计"]
], [.92, 3.48, 2.3]),
("p", "核查日期为2026年10月15日。工作区为D盘deepseek工作区下auto-workflow-python。源码文件指纹随构建记录保存；本报告不包含密钥、账户凭据、真实评论或客户信息。"),
("p", "最终建议是先建立可靠证据层，再补充功能比较和供需映射，最后输出有状态、有反证、有验证计划的产品机会与产品线候选。该顺序可以复用现有流程，并减少由标签和通用文案直接跳到立项结论的风险。")
])
]

doc = Document()
sec = doc.sections[0]
sec.page_width = Inches(8.5)
sec.page_height = Inches(11)
sec.top_margin = Inches(.66)
sec.bottom_margin = Inches(.65)
sec.left_margin = Inches(.9)
sec.right_margin = Inches(.9)
sec.header_distance = Inches(.28)
sec.footer_distance = Inches(.3)

def font_style(style, size, bold=False):
    style.font.name = "Microsoft YaHei"
    style.font.size = Pt(size)
    style.font.bold = bold
    style.font.italic = False
    style.font.color.rgb = RGBColor(0, 0, 0)
    rpr = style.element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn("w:" + key), "Microsoft YaHei")

for name, size, bold in [("Normal", 10.7, False), ("Title", 23, True), ("Subtitle", 11, False),
                         ("Heading 1", 17, True), ("Heading 2", 12, True)]:
    font_style(doc.styles[name], size, bold)
    pf = doc.styles[name].paragraph_format
    pf.space_after = Pt(7)
    pf.line_spacing = 1.28
    if name.startswith("Heading"):
        pf.keep_with_next = True
        pf.space_before = Pt(10)

doc.styles["Normal"].paragraph_format.widow_control = True
for style_name in ("Title", "Subtitle"):
    ppr = doc.styles[style_name].element.find(qn("w:pPr"))
    if ppr is not None:
        for border in list(ppr.findall(qn("w:pBdr"))):
            ppr.remove(border)

header = sec.header.paragraphs[0]
header.text = "产品机会发现与VOC分析  内部评审报告"
header.style = doc.styles["Normal"]
for r in header.runs:
    r.font.size = Pt(8)
    r.font.color.rgb = RGBColor(0, 0, 0)
header.paragraph_format.space_after = Pt(0)
footer = sec.footer.paragraphs[0]
footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
footer.add_run("2026年10月15日    ")
field = OxmlElement("w:fldSimple")
field.set(qn("w:instr"), "PAGE")
footer._p.append(field)
for r in footer.runs:
    r.font.size = Pt(8)

def para(text):
    p = doc.add_paragraph(text)
    p.paragraph_format.space_after = Pt(8)
    return p

def table(headers, rows, widths):
    t = doc.add_table(rows=1, cols=len(headers))
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    props = t._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement("w:" + edge)
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:color"), "D9D9D9")
        borders.append(el)
    props.append(borders)
    margins = OxmlElement("w:tblCellMar")
    for edge in ("top", "bottom", "left", "right"):
        el = OxmlElement("w:" + edge)
        el.set(qn("w:w"), "80" if edge in ("top", "bottom") else "95")
        el.set(qn("w:type"), "dxa")
        margins.append(el)
    props.append(margins)
    for i,w in enumerate(widths):
        t.columns[i].width = Inches(w)
    for row_index, values in enumerate([headers] + rows):
        row = t.rows[0] if row_index == 0 else t.add_row()
        trpr = row._tr.get_or_add_trPr()
        if row_index == 0:
            repeat = OxmlElement("w:tblHeader")
            trpr.append(repeat)
        no_split = OxmlElement("w:cantSplit")
        trpr.append(no_split)
        for i, value in enumerate(values):
            cell = row.cells[i]
            cell.width = Inches(widths[i])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            shade = OxmlElement("w:shd")
            shade.set(qn("w:fill"), "DDE7EE" if row_index == 0 else ("F5F7F9" if row_index % 2 == 0 else "FFFFFF"))
            cell._tc.get_or_add_tcPr().append(shade)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.line_spacing = 1.13
            if i == 0:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(str(value))
            run.font.name = "Microsoft YaHei"
            run.font.size = Pt(9.4)
            run.font.bold = row_index == 0
            run.font.color.rgb = RGBColor(0, 0, 0)
            run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(0)
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.line_spacing = Pt(3)
    spacer.add_run().font.size = Pt(2)
    return t

markdown = ["# " + TITLE, "", "核查日期 2026年10月15日", ""]
for index, (heading, blocks) in enumerate(PAGES):
    if index:
        doc.add_page_break()
    if index == 0:
        title = doc.add_paragraph(TITLE, "Title")
        title.paragraph_format.space_after = Pt(9)
        doc.add_paragraph("现有能力核查与产品机会分析设计", "Subtitle")
        p = doc.add_paragraph("2026年10月15日  |  源码核查与设计建议  |  V1")
        for r in p.runs:
            r.font.size = Pt(9)
        p.paragraph_format.space_after = Pt(13)
    doc.add_heading(str(index+1) + " " + heading, 1)
    markdown.extend(["## " + str(index+1) + " " + heading, ""])
    for block in blocks:
        if block[0] == "p":
            para(block[1])
            markdown.extend([block[1], ""])
        elif block[0] == "h2":
            doc.add_heading(block[1], 2)
            markdown.extend(["### " + block[1], ""])
        else:
            _, headers, rows, widths = block
            table(headers, rows, widths)
            markdown.append("| " + " | ".join(headers) + " |")
            markdown.append("| " + " | ".join(["---"]*len(headers)) + " |")
            for row in rows:
                markdown.append("| " + " | ".join(str(x).replace("\n"," / ") for x in row) + " |")
            markdown.append("")

doc.core_properties.title = TITLE
doc.core_properties.subject = "现有自动化流程能力核查 产品机会发现与VOC分析设计"
doc.core_properties.author = "项目研究与系统设计"
doc.core_properties.keywords = "产品功能 产品线 VOC 好评 痛点 Agent"
doc.save(FILE)
md_path = OUT / (TITLE + "_20261015.md")
md_path.write_text("\n".join(markdown), encoding="utf-8")
fingerprints = []
for sid, relative, use in SOURCES:
    p = ROOT / relative
    if not p.is_file():
        raise FileNotFoundError(p)
    fingerprints.append({"id":sid,"path":str(p),"purpose":use,"sha256":hashlib.sha256(p.read_bytes()).hexdigest()})
(WORK/"source_manifest.json").write_text(json.dumps({"review_date":"2026-10-15","sources":fingerprints,"docx":str(FILE),"logical_sections":len(PAGES)},ensure_ascii=False,indent=2),encoding="utf-8")
print(json.dumps({"docx":str(FILE),"source":str(md_path),"sections":len(PAGES),"tables":len(doc.tables),"characters":sum(len(p.text) for p in doc.paragraphs)},ensure_ascii=False))
