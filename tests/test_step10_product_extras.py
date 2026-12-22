from steps.step10_variants import Step10Variants, _extract_product_extras
from steps.step14_traffic_split import Step14TrafficSplit


def test_realistic_title_and_documents_are_extracted_only_from_product_sections():
    html = '''
      <div class="dp-title-differentiators">related item, ignore</div>
      <div id="titleSection"><h1 id="title">Product</h1>
        <div class="a-section dp-title-differentiators"><span>700-watt &amp; cups</span></div>
      </div>
      <a href="https://example.com/other.pdf">Other PDF</a>
      <div id="productDocuments_feature_div"><div>
        <a href="https://m.media-amazon.com/images/I/guide.pdf">User Guide (PDF)</a>
        <a href="https://m.media-amazon.com/images/I/manual.pdf">User Manual (PDF)</a>
        <a href="javascript:void(0)">User Manual (PDF)</a>
        <a href="https://example.com/not-a-document">Other</a>
      </div></div>
      <div id="pqv-documents"><a href="https://m.media-amazon.com/images/I/guide.pdf?ref=dp_product_quick_view">User Guide (PDF)</a></div>
    '''
    highlight, links = _extract_product_extras(html, "https://www.amazon.com/dp/B01FHOWYA2")
    assert highlight == "700-watt & cups"
    assert links == [
        {"label": "User Guide (PDF)", "url": "https://m.media-amazon.com/images/I/guide.pdf"},
        {"label": "User Manual (PDF)", "url": "https://m.media-amazon.com/images/I/manual.pdf"},
    ]


def test_missing_fields_and_legacy_record_export_empty():
    assert _extract_product_extras('<div id="titleSection">Title</div>', 'https://www.amazon.com/') == ('', [])
    df = Step10Variants()._build_detail_df([{"request_asin": "B01FHOWYA2", "ok": True}])
    assert df.loc[0, "亮点"] == ""
    assert df.loc[0, "产品PDF 链接"] == ""


def test_variant_values_and_downstream_fields_are_preserved():
    records = [{"request_asin": "B01FHOWYA2", "parent_asin": "B01FHOWYA2", "ok": True,
                "highlights": "Bright feature", "product_pdfs": [
                    {"label": "User Guide (PDF)", "url": "https://example.com/guide.pdf"},
                    {"label": "User Manual (PDF)", "url": "https://example.com/manual.pdf"}]}]
    df = Step10Variants()._build_detail_df(records)
    assert df.loc[0, "亮点"] == "Bright feature"
    assert df.loc[0, "产品PDF 链接"].count("https://") == 2
    assert "; " in df.loc[0, "产品PDF 链接"] and "\n" not in df.loc[0, "产品PDF 链接"]
    step14 = Step14TrafficSplit()
    step14._colreg(df.columns)
    processed = step14._finalize_processed(df)
    assert processed.loc[0, "亮点"] == df.loc[0, "亮点"]
    assert processed.loc[0, "产品PDF 链接"] == df.loc[0, "产品PDF 链接"]
