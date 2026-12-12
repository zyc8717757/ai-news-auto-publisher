from types import SimpleNamespace

import pytest

from ai_news.quantities import (
    claim_clause,
    quantities,
    source_passages,
    validate_anchors,
    validate_quantities,
)


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        ("Raised $870 million at a $7.5 billion valuation.", "融资8.7亿美元，估值75亿美元。"),
        ("Raised US$1,200,000.", "融资120万美元。"),
        ("Latency is 2 seconds.", "延迟为2000毫秒。"),
        ("Video length from 1 minute to over 10.", "视频时长从1分钟延长至超过10分钟。"),
        ("The error rate fell by 90 percent.", "错误率降低90%。"),
        ("The error rate fell by 90 percent.", "错误率降低百分之90。"),
        ("Data harvested fell by 90 to 99 percent.", "数据采集量降低90%至99%。"),
        ("Two devices run the model.", "使用2台设备运行模型。"),
        ("Four tests showed one improvement.", "四次测试中仅一次显示提升。"),
        ("Eleven tests were run.", "进行了十一次测试。"),
        ("Error rate is 90 percent.", "错误率为九成。"),
        ("checkpoint==4.3.0", "checkpoint 4.3.0版本发布。"),
        ("2026-10-09", "于10月9日发布。"),
        ("Storage is 1 GB.", "存储容量为1000 MB。"),
        ("Memory is 1 GiB.", "内存容量为1024 MiB。"),
        ("Raised US$1.75bn.", "融资17.5亿美元。"),
        ("Raised $5.8 trillion.", "融资5.8万亿美元。"),
        ("Raised $1.2-1.5bn.", "融资12亿至15亿美元。"),
        ("Raised $1 billion to $5.", "融资10亿美元至5美元。"),
        ("Raised $1.2 million to $1.5 billion.", "融资120万美元至15亿美元。"),
        ("The error rate is 10 percent.", "错误率为百分之十。"),
        ("The error rate is 10 percent.", "错误率为十百分比。"),
        ("The error rate rose by 10 percentage points.", "错误率上升十个百分点。"),
        ("Raised CNY 100 million.", "融资1亿元。"),
        ("融资一亿元。", "融资10000万元。"),
        ("Raised CNY 100.", "融资100元。"),
        ("Storage is 1 million bytes.", "存储容量为1000000字节。"),
        ("Storage is 1 million GB.", "存储容量为1000000000000000字节。"),
        ("Revenue was 90 to 99 percent.", "营收为90%至99%。"),
        ("Revenue was 0 to 0 percent.", "营收为0%至0%。"),
        ("Revenue was 5 to 0 percent.", "营收为5%至0%。"),
        ("Latency is 0 seconds to 1.", "延迟为0秒至1秒。"),
    ],
)
def test_exact_translations_and_unit_conversions(source, translation):
    validate_quantities(translation, [source])


@pytest.mark.parametrize(
    "source,translation",
    [
        ("Two updates to our August 2026 Risk Report.", "更新了2026年8月的风险报告"),
        ("In August 2026, we published our report.", "更新了8月的风险报告"),
        ("Since launching Playground in the U.S. this October, we expanded.", "今年10月在美国推出"),
        ("The product launched in May.", "产品于5月推出"),
        ("In August 2026, we published our report.", "更新了2026 年 8 月的报告"),
        ("2026-08-10", "报告于2026年8月发布"),
        ("Introducing GPT‑6.3 Astra", "发布GPT-6.3 Astra"),
        ("The model is GPT-6.3.", "发布GPT‑6.3"),
    ],
)
def test_translated_month_and_model_identifier_preserve_verbatim_anchors(source, translation):
    validate_quantities(translation, [source])
    assert len(quantities(translation)) == 1
    validate_anchors({"summary": translation}, {"e": source}, [anchor(translation, source)])


@pytest.mark.parametrize(
    "source,claim",
    [
        ("August 2026", "性能提升8倍"),
        ("August 2026", "有8个模型"),
        ("August 2026", "更新了2025年8月报告"),
        ("August 2026", "报告于8月10日发布"),
        ("August 2026", "更新了9月报告"),
        ("It may be available later.", "产品于5月推出"),
        ("It launched this October.", "产品于2024年10月推出"),
        ("It launched this October.", "产品于10月9日推出"),
        ("GPT‑6.3", "发布GPT-6.4"),
        ("GPT‑6.3", "分数为6.3"),
        ("GPT‑6.3-pro", "发布GPT-6.3"),
    ],
)
def test_calendar_and_identifier_do_not_support_unrelated_claims(source, claim):
    with pytest.raises(ValueError):
        validate_quantities(claim, [source])


@pytest.mark.parametrize("ending", [".", ". Next sentence.", "。", ",", ")"])
def test_sentence_punctuation_cannot_truncate_release_version(ending):
    parsed = quantities("The langchain-core version is 1.8.0" + ending)
    assert parsed[0].unit == "version" and parsed[0].value == "1.8.0"
    validate_quantities(
        "最低langchain-core版本为1.8.0。", ["The minimum langchain-core version is 1.8.0" + ending]
    )


def test_actual_langchain_minimum_versions_have_resolvable_indexed_anchors():
    source = "The minimum supported version is now Python 3.11, and the minimum `langchain-core` version is now 1.8.0."
    text = "最低支持Python3.11，langchain-core最低版本为1.8.0。"
    passage = source_passages({"e": source})[0]
    anchors = [
        SimpleNamespace(
            field="summary",
            output_index=i,
            output_quote=claim_clause(text, i),
            evidence_id="e",
            source_quote=passage["text"],
        )
        for i in range(2)
    ]
    validate_anchors({"summary": text}, {"e": source}, anchors)


def test_named_python_versions_preserve_trailing_zero_and_ignore_spacing():
    validate_quantities("仍支持Python3.10。", ["Still supports Python 3.10."])
    validate_quantities("最低支持版本为3.11。", ["The minimum supported version is now Python 3.11."])
    validate_quantities("Python版本为3.11。", ["Requires Python 3.11."])
    validate_quantities("版本2.0已发布。", ["Released v2.0."])
    with pytest.raises(ValueError):
        validate_quantities("仍支持Python 3.1。", ["Still supports Python 3.10."])
    with pytest.raises(ValueError):
        validate_quantities("最低版本为3.1。", ["Requires Python 3.10."])


@pytest.mark.parametrize("suffix", ["-rc.1", "+build.12", "-alpha.1+build.12"])
def test_version_qualifiers_are_not_erased_with_sentence_punctuation(suffix):
    source = "Release 1.8.0" + suffix + "."
    assert quantities(source)[0].value == "1.8.0" + suffix
    validate_quantities("版本1.8.0" + suffix + "已发布。", [source])
    with pytest.raises(ValueError):
        validate_quantities("版本1.8.0已发布。", [source])


@pytest.mark.parametrize(
    ("source", "unsupported"),
    [
        ("2026-10-13T09:28:27Z", "性能提高13%。"),
        ("Raised $870 million.", "融资8.7亿欧元。"),
        ("Valuation $7.5 billion.", "估值7.5亿美元。"),
        ("The error rate fell by 90 percent.", "错误率降低90个百分点。"),
        ("Speed increased 2x.", "速度提高2%。"),
        ("Latency is 2 seconds.", "延迟为2毫秒。"),
        ("Memory is 1 GB.", "内存容量为1 TB。"),
        ("Raised $1 billion to $5.", "融资10亿美元至50亿美元。"),
        ("The error rate is 10 percent.", "错误率为百分之九十。"),
        ("The error rate is 10 percent.", "错误率为十个百分点。"),
        ("Raised USD 100 million.", "融资1亿元。"),
        ("Storage is 1 million GB.", "存储容量为1000000字节。"),
        ("Four tests were run.", "进行了三四次测试。"),
    ],
)
def test_digits_cannot_cross_date_currency_scale_or_dimension(source, unsupported):
    with pytest.raises(ValueError):
        validate_quantities(unsupported, [source])


def test_amount_conversion_preserves_decimal_precision():
    with pytest.raises(ValueError, match="magnitude"):
        validate_quantities(
            "融资3亿美元。",
            ["Raised $0.300000000000000001 billion."],
        )


def test_chinese_numeral_currency_amount_still_requires_arabic_digits():
    with pytest.raises(ValueError, match="Arabic digits"):
        validate_quantities("融资一亿元。", ["Raised CNY 100 million."])


def anchor(output="融资8.7亿美元", source="Raised $870 million", evidence_id="e"):
    return SimpleNamespace(field="summary", output_quote=output, source_quote=source, evidence_id=evidence_id)


@pytest.mark.parametrize("missing_index", [None, 0, 1, 2])
def test_indexed_anchor_checks_only_its_number_but_requires_every_number(missing_index):
    text = "模型Gemini 4的输入价格为1.5美元且输出价格为7.5美元。"
    excerpts = [
        "Introducing Gemini 4.",
        "Input costs $1.50 per million tokens.",
        "Output costs $7.50 per million tokens.",
    ]
    sources = {str(i): value for i, value in enumerate(excerpts)}
    anchors = [
        SimpleNamespace(
            field="summary",
            output_index=i,
            output_quote=claim_clause(text, i),
            source_quote=excerpts[i],
            evidence_id=str(i),
        )
        for i in range(3)
        if i != missing_index
    ]
    if missing_index is None:
        validate_anchors({"summary": text}, sources, anchors)
    else:
        with pytest.raises(ValueError, match="missing semantic audit"):
            validate_anchors({"summary": text}, sources, anchors)


def test_semantic_audit_requires_cited_verbatim_metric_passages_and_complete_coverage():
    fields = {"summary": "该公司融资8.7亿美元，估值75亿美元。"}
    sources = {"e": "Raised $870 million at a $7.5 billion valuation."}
    checks = [anchor(), anchor("估值75亿美元", "$7.5 billion valuation")]
    validate_anchors(fields, sources, checks)
    with pytest.raises(ValueError, match="missing semantic audit"):
        validate_anchors(fields, sources, checks[:1])
    with pytest.raises(ValueError, match="Unverified"):
        validate_anchors(fields, sources, [anchor(source="Raised $870 million yesterday")])
    with pytest.raises(ValueError, match="Unverified"):
        validate_anchors(fields, sources, [anchor(evidence_id="other_event")])
    with pytest.raises(ValueError, match="metric context"):
        validate_anchors(fields, sources, [anchor("8.7亿美元", "$870 million")])


def test_same_digit_elsewhere_cannot_supply_an_anchor():
    sources = {"e": "Revenue $870 million. Raised $7.5 billion."}
    with pytest.raises(ValueError, match="quantity mismatch"):
        validate_anchors({"summary": "融资8.7亿美元。"}, sources, [anchor(source="Raised $7.5 billion")])


def test_matching_value_does_not_justify_a_different_metric_or_change_basis():
    with pytest.raises(ValueError, match="metric mismatch"):
        validate_anchors(
            {"summary": "融资8.7亿美元。"},
            {"e": "Revenue $870 million."},
            [anchor(source="Revenue $870 million")],
        )
    with pytest.raises(ValueError, match="metric mismatch"):
        validate_anchors(
            {"summary": "攻击成功率降低90%。"},
            {"e": "The amount of data harvested fell by 90%."},
            [anchor("攻击成功率降低90%", "The amount of data harvested fell by 90%")],
        )
    with pytest.raises(ValueError, match="change basis"):
        validate_anchors(
            {"summary": "错误率降低了90%。"},
            {"e": "Error rate reduced to 90%."},
            [anchor("错误率降低了90%", "Error rate reduced to 90%")],
        )
    mixed_metrics = "Revenue reduced by 90%, profit reduced to 90%."
    validate_anchors(
        {"summary": "营收降低了90%。"},
        {"e": mixed_metrics},
        [anchor("营收降低了90%", mixed_metrics)],
    )
    with pytest.raises(ValueError, match="change basis"):
        validate_anchors(
            {"summary": "营收降至90%。"},
            {"e": mixed_metrics},
            [anchor("营收降至90%", mixed_metrics)],
        )
    with pytest.raises(ValueError, match="metric mismatch"):
        validate_anchors(
            {"summary": "融资75亿美元。"},
            {"e": "Raised $870 million at a $7.5 billion valuation."},
            [anchor("融资75亿美元", "Raised $870 million at a $7.5 billion valuation")],
        )


def test_each_amount_in_a_multi_metric_quote_uses_its_nearest_metric():
    source = "Raised $870 million and a valuation of $7.5 billion."
    fields = {"summary": "该公司融资8.7亿美元，估值75亿美元。"}
    validate_anchors(
        fields,
        {"e": source},
        [
            anchor("融资8.7亿美元", source),
            anchor("估值75亿美元", source),
        ],
    )


def test_equal_amounts_still_require_the_claimed_metric_to_appear_in_evidence():
    source = "Revenue was $870 million and valuation was $870 million."
    with pytest.raises(ValueError, match="metric mismatch"):
        validate_anchors(
            {"summary": "融资8.7亿美元。"},
            {"e": source},
            [anchor("融资8.7亿美元", source)],
        )


def test_duplicate_amount_under_the_claimed_and_another_metric_can_match_by_context():
    source = "Funding was $870 million and revenue was $870 million."
    validate_anchors(
        {"summary": "融资8.7亿美元。"},
        {"e": source},
        [anchor("融资8.7亿美元", source)],
    )


def test_metric_clause_boundary_keeps_thousands_commas_inside_the_amount():
    source = "Revenue was $1,000, profit was $2,000."
    validate_anchors(
        {"summary": "营收为1,000美元。"},
        {"e": source},
        [anchor("营收为1,000美元", source)],
    )


def test_coordinated_metrics_sharing_one_number_remain_ambiguous():
    source = "Revenue and profit were both $870 million."
    with pytest.raises(ValueError, match="ambiguous metrics"):
        validate_anchors(
            {"summary": "营收为8.7亿美元。"},
            {"e": source},
            [anchor("营收为8.7亿美元", source)],
        )
