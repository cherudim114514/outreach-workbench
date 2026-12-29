import csv
import hashlib
import re
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from openpyxl import load_workbook
from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.styles.numbers import is_datetime

ALIASES = {
    "part": ("modelpartno", "partnumber", "partno", "part", "model", "sku", "料号", "完整料号", "产品料号", "型号", "产品型号"),
    "price": ("unitprice", "priceunit", "indicativeunitprice", "price", "报价", "参考单价", "美金单价", "美元单价", "单价"),
    "brand": ("brand", "品牌"),
    "description": ("configurationdescription", "description", "configuration", "规格", "产品描述", "描述", "配置"),
    "condition": ("condition", "成色", "状态"),
    "quantity": ("qty", "quantity", "数量", "库存"),
    "currency": ("currency", "币种"),
    "terms": ("incoterm", "incoterms", "terms", "贸易条款"),
    "lead": ("leadtime", "交期", "预计交期"),
    "valid_through": ("validthrough", "expirydate", "有效截止日", "有效期至"),
}
CURRENCIES = {"USD", "EUR", "GBP", "HKD", "CNY", "JPY", "CAD", "AUD", "SGD", "AED", "CHF"}
CONDITIONS = {"new": "New", "brand new": "New", "全新": "New", "ref": "Refurbished",
              "refurbished": "Refurbished", "翻新": "Refurbished", "二手": "Used", "used": "Used",
              "clean pull": "Clean pull", "拆机": "Clean pull"}
NO_STOCK = re.compile(r"\b(?:out of stock|no stock|oos|n/a)\b|缺货|无货|无库存", re.I)
CONTACT_HEADERS = {
    "company": ("公司", "公司名称"), "name": ("联系人", "联系人姓名", "姓名"),
    "email": ("邮箱", "电子邮箱", "邮箱地址"), "part": ("完整料号", "料号", "产品料号", "part number", "P/N"),
    "demand_at": ("需求时间", "需求日期"), "verified_on": ("核实日期", "核实时间"),
    "source": ("核实依据", "来源", "核实来源"), "purpose": ("联系类型",),
}


def string(value):
    return "" if value is None else str(value).strip()


def key(value):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", string(value).lower())


def part_key(value):
    return string(value).upper()


def iso_day(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    return date.fromisoformat(string(value)).isoformat()


def decimal_price(value):
    raw = re.sub(r"^(?:[A-Z]{3}\s*|[$€£¥]\s*)", "", string(value), flags=re.I)
    if "," in raw:
        if not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", raw):
            return ""
        raw = raw.replace(",", "")
    try:
        price = Decimal(raw)
    except InvalidOperation:
        return ""
    if not price.is_finite() or price <= 0 or price > 1_000_000_000 or price.as_tuple().exponent < -6:
        return ""
    return format(price, "f")


def red(cell):
    fill = cell.fill.fgColor if cell.fill.patternType == "solid" else None
    for color in (cell.font.color, fill):
        if color is None:
            continue
        rgb = color.rgb if color.type == "rgb" else (
            COLOR_INDEX[color.indexed] if color.type == "indexed" and color.indexed < len(COLOR_INDEX) else ""
        )
        if rgb[-6:].upper() in {"FF0000", "C00000", "9C0006", "FFC7CE"}:
            return True
    return False


def headers(cells):
    result = {}
    for pos, cell in enumerate(cells):
        label = key(cell)
        if label == "pn":
            label = "partno"
        if re.match(r"^(?:unitprice|priceunit|indicativeunitprice|单价)(?:usd|eur|gbp|hkd|cny|jpy|cad|aud|sgd|aed|chf)?$", label):
            result.setdefault("price", []).append(pos)
        else:
            for field, aliases in ALIASES.items():
                if label in aliases:
                    result.setdefault(field, []).append(pos)
    return result


def import_quotes(path, sheet_name="", defaults=None):
    path = Path(path)
    raw = path.read_bytes()
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ValueError("请选择 .xlsx 或 .xlsm 报价表")
    with BytesIO(raw) as stream:
        workbook = load_workbook(stream, data_only=True)
        try:
            sheet = workbook[sheet_name] if sheet_name else workbook.active
            return read_sheet(sheet, path.name, hashlib.sha256(raw).hexdigest(), defaults or {})
        finally:
            workbook.close()


def list_sheets(path):
    with open(path, "rb") as stream:
        book = load_workbook(stream, read_only=True)
        try:
            return book.sheetnames
        finally:
            book.close()


def read_sheet(sheet, filename, digest, defaults):
    values = {}
    columns = None
    for cells in sheet.iter_rows(max_row=min(sheet.max_row, 40)):
        columns = headers([cell.value for cell in cells])
        if {"part", "price"} <= columns.keys():
            break
        for label, value in zip(cells, cells[1:]):
            if string(value.value) and key(label.value) in {"date", "validity", "currency", "incoterm", "quotationno", "报价日期", "有效期", "币种", "贸易条款"}:
                values[key(label.value)] = value
    if not columns or not {"part", "price"} <= columns.keys():
        raise ValueError("找不到报价表头。请将「完整料号」和「单价」放在同一行，且表头须在前 40 行。")
    if any(len(positions) > 1 for positions in columns.values()):
        raise ValueError("有多个同类报价栏，请先在报价表中明确本次使用的列")
    col = {field: positions[0] for field, positions in columns.items()}
    header_row = cells[0].row
    header_currency = next((code for code in sorted(CURRENCIES) if code in string(cells[col["price"]].value).upper()), "")
    source = {field: {"cell": value.coordinate, "raw": string(value.value)} for field, value in values.items()}
    def meta(*labels):
        return next((values[k].value for k in labels if k in values), "")
    quoted_on = ""
    if meta("date", "报价日期"):
        quoted_on = iso_day(meta("date", "报价日期"))
    valid_through = ""
    validity = re.fullmatch(r"(\d+)\s*(?:days?|天)", string(meta("validity", "有效期")), re.I)
    if validity and quoted_on and int(validity[1]) > 0:
        valid_through = (date.fromisoformat(quoted_on) + timedelta(days=int(validity[1]) - 1)).isoformat()
    rows = []
    for cells in sheet.iter_rows(min_row=header_row + 1):
        model = cells[col["part"]]
        if not string(model.value):
            continue
        row = {field: string(cells[index].value) for field, index in col.items()}
        evidence = {field: {"cell": cells[index].coordinate, "raw": row[field]} for field, index in col.items()}
        blocked = ""
        issues = []
        if any(cell.value is not None and red(cell) for cell in cells):
            blocked = "标红，留给同事"
        elif any(NO_STOCK.search(x) for x in (row.get("quantity", ""), row.get("condition", ""), row["price"])) or row.get("quantity") in {"0", "0.0"}:
            blocked = "缺货"
        if sheet.row_dimensions[model.row].hidden:
            issues.append("报价行隐藏")
        row["part"] = part_key(model.value)
        row["price"] = decimal_price(row["price"])
        prefix = re.match(r"^([A-Z]{3})\b", evidence["price"]["raw"].upper())
        price_currency = prefix[1] if prefix and prefix[1] in CURRENCIES else ""
        currency_claims = [string(x).upper() for x in (row.get("currency"), meta("currency", "币种"), header_currency, price_currency) if string(x)]
        row["currency"] = (currency_claims or [string(defaults.get("currency")).upper()])[0]
        if len(set(currency_claims)) > 1:
            issues.append("报价行、表头或单价格中的币种冲突")
        row["terms"] = row.get("terms") or string(meta("incoterm", "贸易条款")) or string(defaults.get("terms"))
        row["lead"] = row.get("lead") or string(defaults.get("lead"))
        row["valid_through"] = row.get("valid_through") or valid_through or string(defaults.get("valid_through"))
        if row["valid_through"]:
            try:
                source_date = cells[col["valid_through"]].value if evidence.get("valid_through", {}).get("raw") else row["valid_through"]
                row["valid_through"] = iso_day(source_date)
            except ValueError:
                row["valid_through"] = ""
                issues.append("有效期日期格式不明")
        row["condition"] = CONDITIONS.get(row.get("condition", "").casefold(), row.get("condition", ""))
        row.update(row=model.row, issues=issues, blocked=blocked, evidence=evidence, decision="")
        rows.append(row)
    counts = Counter(row["part"] for row in rows if not row["blocked"])
    prices = sorted(Decimal(row["price"]) for row in rows if row["price"] and not row["blocked"])
    for row in rows:
        if counts[row["part"]] > 1:
            row["issues"].append("同一完整料号有多行报价")
        if not row.get("description"):
            row["issues"].append("规格为空")
        if row["price"] and len(prices) >= 5 and Decimal(row["price"]) > 10 * prices[len(prices) // 2]:
            row["issues"].append("单价高于表内中位数十倍，请对照原单价和单位")
    if not rows:
        raise ValueError("报价表没有可读取的料号行")
    return dict(file=filename, sheet=sheet.title, sha256=digest, header=header_row, quoted_on=quoted_on, metadata=source, rows=rows)


def row_problems(row, today, quoted_on=""):
    problems = []
    for field, label in (("brand", "品牌"), ("condition", "成色"), ("terms", "贸易条款"), ("lead", "交期")):
        if not string(row.get(field)):
            problems.append(f"缺少{label}")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9._+ /-]{1,99}", part_key(row.get("part"))) or not re.search(r"\d", part_key(row.get("part"))):
        problems.append("完整料号待核")
    if not decimal_price(row.get("price")):
        problems.append("单价无效")
    if row.get("currency") not in CURRENCIES:
        problems.append("币种待核")
    try:
        until = date.fromisoformat(row.get("valid_through", ""))
        if until < today:
            problems.append("报价已过期")
        if quoted_on and (until.isoformat() < quoted_on or today.isoformat() < quoted_on):
            problems.append("报价日期与当前日期或有效期冲突")
    except ValueError:
        problems.append("报价有效期待核")
    if row.get("issues") and row.get("decision") != "confirmed":
        problems.extend(row["issues"])
    return problems


def contact_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        try:
            columns = next(reader, [])
            indexes = contact_columns(columns)
            rows = []
            for cells in reader:
                if not any(string(cell) for cell in cells):
                    continue
                if any(string(cell) for cell in cells[len(columns):]) or any(
                    index >= len(cells) for field, index in indexes.items() if field != "purpose"
                ):
                    raise ValueError(f"联系人 CSV 第 {reader.line_num} 行的列数与表头不一致，请检查逗号或漏填的单元格。")
                rows.append({field: string(cells[index]) if index < len(cells) else "" for field, index in indexes.items()} |
                            {"source_row": reader.line_num})
            return rows
        except UnicodeError as exc:
            raise ValueError("联系人 CSV 请另存为 CSV UTF-8（逗号分隔）。") from exc
        except csv.Error as exc:
            raise ValueError(f"联系人 CSV 第 {reader.line_num} 行格式有误，请检查引号和逗号。") from exc


def contact_columns(columns):
    indexes = {}
    for field, aliases in CONTACT_HEADERS.items():
        labels = {key(label) for label in (field, *aliases)}
        matches = [index for index, label in enumerate(columns) if key(label) in labels]
        if len(matches) > 1:
            raise ValueError(f"联系人表有多个「{aliases[0]}（{field}）」栏，请保留本次使用的一列。")
        if matches:
            indexes[field] = matches[0]
    missing = [f"{aliases[0]}（{field}）" for field, aliases in CONTACT_HEADERS.items()
               if field != "purpose" and field not in indexes]
    if missing:
        raise ValueError("联系人表第一行缺少表头：" + "、".join(missing) + "。可下载联系人模板核对。")
    return indexes


def read_contacts_sheet(sheet, zone_name=""):
    if sheet.max_row * sheet.max_column > 400000:
        raise ValueError("联系人工作表过大，请保留本批使用的行和列。")
    try:
        zone = ZoneInfo(zone_name) if zone_name else None
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("需求时间时区无效，请填写来源时区，例如 Asia/Shanghai。") from exc
    sheet_rows = iter(sheet.iter_rows())
    indexes = contact_columns([cell.value for cell in next(sheet_rows, ())])
    rows = []
    for number, cells in enumerate(sheet_rows, 2):
        row = {field: string(cells[index].value) for field, index in indexes.items()}
        if not any(row.values()):
            continue
        verified = cells[indexes["verified_on"]].value
        if isinstance(verified, datetime):
            row["verified_on"] = verified.date().isoformat()
        demand = cells[indexes["demand_at"]]
        if isinstance(demand.value, datetime) and is_datetime(demand.number_format) == "date":
            row["demand_at"] = demand.value.date().isoformat()
        if zone and re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", row["demand_at"]):
            try:
                local = datetime.fromisoformat(row["demand_at"])
            except ValueError:
                pass  # Keep the source value for the preview's field-specific error.
            else:
                if local.tzinfo is None:
                    first, second = local.replace(tzinfo=zone, fold=0), local.replace(tzinfo=zone, fold=1)
                    if first.utcoffset() == second.utcoffset():
                        row["demand_at"] = first.isoformat()
                    else:
                        row["demand_problem"] = "需求时间（demand_at）落在夏令时切换点，请填写带明确时区偏移的时间。"
        rows.append(row | {"source_sheet": sheet.title, "source_row": number})
    return rows


def contact_template():
    from openpyxl import Workbook

    with BytesIO() as output:
        book = Workbook()
        try:
            sheet = book.active
            sheet.title = "联系人"
            sheet.append([aliases[0] for aliases in CONTACT_HEADERS.values()])
            sheet.freeze_panes = "A2"
            for column, width in zip("ABCDEFGH", (25, 22, 35, 25, 35, 18, 30, 18)):
                sheet.column_dimensions[column].width = width
            for column in "CDE":
                sheet.column_dimensions[column].number_format = "@"
            book.save(output)
            return output.getvalue()
        finally:
            book.close()

