import io, json, zipfile
import pytest
from advisor import portfolio as pfm
from tests import fixtures as fx


def _import(*kinds):
    return pfm.import_files([(f"{k}.xlsx", fx.ALL[k]()) for k in kinds])


def test_all_five_reports_detected_regardless_of_filename():
    res = pfm.import_files([(f"random_name_{i}.xlsx", fn()) for i, fn in enumerate(fx.ALL.values())])
    assert not res["errors"], res["errors"]
    assert {i["type"] for i in res["imported"]} == set(fx.ALL)


def test_parsed_values():
    pf = _import(*fx.ALL)["portfolio"]
    s = {x["name"]: x for x in pf["stocks"]}
    assert s["ALPHA CORP LTD"]["qty"] == 10 and s["ALPHA CORP LTD"]["avg_price"] == 50
    assert len(pf["mfs"]) == 2 and pf["mfs"][0]["invested"] == 3000.0 and pf["mfs"][0]["sub_category"] == "Gold"
    assert any(t["type"] == "REDEEM" and t["amount"] == 19800 for t in pf["mf_txns"])  # comma amounts
    assert [o for o in pf["stock_orders"]] and all(o["date"] for o in pf["stock_orders"])
    assert len(pf["stock_orders"]) == 2, "cancelled orders must be ignored"
    assert len(pf["stock_lots"]) == 2 and pf["stock_lots"][0]["date"] == "2023-12-04"
    assert pf["realised_total"] == 22.2


def test_no_personal_identifiers_stored(home):
    _import(*fx.ALL)
    blob = json.dumps(pfm.load())
    raw = b"".join(p.read_bytes() for p in home.rglob("*") if p.is_file())
    for secret in fx.FAKE.values():
        assert secret not in blob, secret
        assert secret.encode() not in raw, secret


def test_reimport_replaces_only_that_section():
    _import(*fx.ALL)
    before = len(pfm.load()["mfs"])
    _import("stock_holdings")
    pf = pfm.load()
    assert len(pf["mfs"]) == before and len(pf["stocks"]) == 2


@pytest.mark.parametrize("content,msg", [
    (b"hello", "Not an .xlsx"),
    (b"PK" + b"\x00" * 50, "Corrupt"),
    (b"x" * (pfm.MAX_FILE_BYTES + 10), "too large"),
])
def test_rejects_bad_files(content, msg):
    r = pfm.import_files([("a.xlsx", content)])
    assert not r["imported"] and msg.lower() in r["errors"][0]["error"].lower()


def test_rejects_macro_and_zipbomb_and_unknown():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("xl/vbaProject.bin", b"x"); z.writestr("[Content_Types].xml", "<x/>")
    assert "macro" in pfm.import_files([("m.xlsx", b.getvalue())])["errors"][0]["error"].lower()
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/big.xml", b"0" * (70 * 1024 * 1024))
    assert b.tell() < pfm.MAX_FILE_BYTES
    assert "unreasonable" in pfm.import_files([("z.xlsx", b.getvalue())])["errors"][0]["error"].lower()
    import openpyxl
    wb = openpyxl.Workbook(); wb.active.append(["random", "stuff"]); bb = io.BytesIO(); wb.save(bb)
    assert "recognise" in pfm.import_files([("r.xlsx", bb.getvalue())])["errors"][0]["error"].lower()


def test_formula_injection_is_inert():
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active
    for r in [["Holdings statement for stocks as on 26-11-2026"], ["Stock Name", "ISIN", "Quantity", "Average buy price", "Buy value", "Closing price"],
              ["=HYPERLINK(\"http://evil\",\"x\")", "INE1", 1, 10, 10, 11]]:
        ws.append(r)
    bb = io.BytesIO(); wb.save(bb)
    res = pfm.import_files([("f.xlsx", bb.getvalue())])
    assert not res["errors"]
    assert "evil" not in json.dumps(res["portfolio"]) and "HYPERLINK" not in json.dumps(res["portfolio"])  # never evaluated or stored


def test_summary_reports_missing():
    _import("stock_holdings")
    s = pfm.summary(pfm.load())
    assert s["has_data"] and "mf_orders" in s["missing"]
