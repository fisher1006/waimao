from __future__ import annotations

import concurrent.futures as futures
import csv
import html
import io
import json
import os
import random
import re
import threading
import time
import urllib.parse
import urllib.robotparser
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree
from xml.sax.saxutils import escape as xml_escape

import requests


ROOT = Path(__file__).resolve().parent
HEADERS = {"User-Agent": "WaimaoLeadCollector/2.0 (internal B2B research)"}
EXPORT_TERMS = (
    "进出口", "进口", "出口", "外贸", "国际贸易", "海外市场", "外销", "跨境贸易",
    "export", "import", "international trade", "overseas", "global market", "trading",
)
COMPETITOR_TERMS = (
    "国际物流", "国际货运", "货代", "货运代理", "报关代理", "报关服务", "代理报关", "报关行",
    "清关服务", "供应链管理", "供应链服务", "仓储物流", "物流服务", "国际快递",
    "海运代理", "空运代理", "进出口代理", "外贸综合服务", "订舱", "双清包税",
    "freight forwarder", "freight forwarding", "customs broker", "customs clearance service",
    "international logistics", "supply chain service", "warehousing logistics", "shipping agent",
)
INDUSTRY_POOL = (
    "电子", "五金", "家具", "服装", "玩具", "机械", "化工", "塑料", "灯具", "建材",
    "食品", "医疗器械", "汽配", "包装", "纺织", "鞋材", "陶瓷", "卫浴", "安防", "新能源",
    "LED", "箱包", "印刷", "模具", "仪器仪表", "泵阀", "电机", "线缆", "玻璃", "不锈钢",
)
CITY_POOL = (
    "深圳", "东莞", "佛山", "广州", "中山", "惠州", "珠海", "江门", "汕头", "宁波",
    "义乌", "温州", "台州", "绍兴", "嘉兴", "金华", "杭州", "苏州", "无锡", "常州",
    "南通", "南京", "上海", "青岛", "烟台", "潍坊", "临沂", "厦门", "泉州", "福州",
    "长沙", "武汉", "成都", "重庆", "天津", "大连", "郑州", "合肥", "西安", "济南",
)
GENERIC_TOPICS = {"外贸", "进出口", "国际贸易", "外贸公司", "进出口公司", "出口", "跨境", "贸易", "线索"}
MANUFACTURER_TERMS = (
    "厂家", "工厂", "生产", "加工", "制造", "定制", "供应商", "批发", "实业", "制品", "设备",
)
TITLE_SERVICE_TERMS = (
    "建站", "网站建设", "外贸推广", "SEO", "独立站", "外贸培训", "获客", "代运营",
    "国际物流", "货运代理", "报关", "货代", "联运", "供应链", "软件", "信息技术",
)
LISTING_TERMS = (
    "电话大全", "名录", "排名", "排行榜", "招聘", "供应信息", "批发市场", "价格表", "展会",
    "新闻", "资讯", "博客", "论坛", "问答", "百科", "黄页", "企业库", "公司库", "官网导航",
    "验证码", "访问异常", "比较好", "推荐", "十大", "哪家好", "多少钱", "怎么样", "有哪些",
    "厂家排名", "信息网", "信息港", "商机", "供求", "采购", "招商", "产业网", "商贸网",
    "门户", "名单", "企业名称", "序号", "最新", "知识站",
)
COMPANY_NAME_RE = re.compile(
    r"[\u4e00-\u9fa5A-Za-z0-9（）()·&·\-]{2,40}?(?:股份有限公司|有限责任公司|有限公司|集团|工厂|厂|公司)"
)
COPYRIGHT_NAME_RE = re.compile(
    r"(?:版权所有|Copyright|©)[^。；|]{0,100}?([\u4e00-\u9fa5A-Za-z0-9（）()·&\-]{4,40}?"
    r"(?:股份有限公司|有限责任公司|有限公司|集团|工厂|厂))",
    re.I,
)
LOCATION_MARKERS = (
    "市", "省", "县", "区", "镇", "香港", "澳门", "台湾",
    "北京", "上海", "天津", "重庆", "广东", "浙江", "江苏", "山东", "福建", "河北",
    "河南", "湖北", "湖南", "安徽", "江西", "四川", "云南", "贵州", "广西", "海南",
    "辽宁", "吉林", "黑龙江", "山西", "陕西", "甘肃", "内蒙古", "新疆", "宁夏", "青海", "西藏",
    "深圳", "东莞", "佛山", "广州", "中山", "惠州", "珠海", "江门", "汕头",
    "宁波", "义乌", "温州", "台州", "绍兴", "嘉兴", "金华", "杭州", "苏州", "无锡",
    "常州", "南通", "南京", "青岛", "烟台", "潍坊", "临沂", "厦门", "泉州",
    "福州", "长沙", "武汉", "成都", "大连", "郑州", "合肥", "西安", "济南",
)
EMAIL_RE = re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d{9}(?!\d)|"
    r"(?<!\d)(?:0\d{2,3}[\s-]?)?\d{7,8}(?!\d)|"
    r"(?<!\d)4\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\d)"
)


@dataclass
class Lead:
    company_name: str
    phone_raw: str
    phone_normalized: str
    phone_validation_status: str = "格式通过"
    website: str = ""
    website_domain: str = ""
    business_email: str = ""
    contact_name: str = ""
    location: str = ""
    industry: str = ""
    discovery_channel: str = ""
    discovery_source_url: str = ""
    contact_source_url: str = ""
    business_evidence: str = ""
    qualification_status: str = "通过"
    qualification_reason: str = ""
    source_query: str = ""
    collected_at: str = ""
    contact_status: str = "待联系"
    contact_result: str | None = None
    contact_result_custom: str = ""
    contact_note: str = ""
    updated_at: str = ""
    updated_by: str = ""
    id: str = ""
    task_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.in_title = False
        self.title_text: list[str] = []
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.href: str | None = None
        self.anchor_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript", "svg", "iframe"}:
            self.skip += 1
        if tag == "title":
            self.in_title = True
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.anchor_text = []
        if tag in {"br", "p", "div", "li", "h1", "h2", "h3", "tr"}:
            self.text.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg", "iframe"} and self.skip:
            self.skip -= 1
        if tag == "title":
            self.in_title = False
        if tag == "a" and self.href is not None:
            self.links.append((self.href, " ".join(self.anchor_text)))
            self.href = None
            self.anchor_text = []

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        value = re.sub(r"\s+", " ", data).strip()
        if not value:
            return
        self.text.append(value)
        if self.in_title:
            self.title_text.append(value)
        if self.href is not None:
            self.anchor_text.append(value)


def load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_url(value: str) -> str | None:
    value = html.unescape(str(value or "").strip())
    if value.startswith("//"):
        value = "https:" + value
    if not value.startswith(("http://", "https://")):
        return None
    parsed = urllib.parse.urlsplit(value)
    if not parsed.netloc:
        return None
    return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", parsed.query, ""))


def normalize_domain(value: str) -> str:
    parsed = urllib.parse.urlsplit(value if "://" in value else f"https://{value}")
    return (parsed.hostname or "").lower().removeprefix("www.")


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or "").strip())
    if digits.startswith("0086") and len(digits) >= 15:
        digits = digits[4:]
    if digits.startswith("86") and len(digits) in {13, 14}:
        digits = digits[2:]
    if len(digits) in {10, 11} and digits[0] in "23456789":
        digits = "0" + digits
    return digits


def validate_phone(value: str) -> str:
    normalized = normalize_phone(value)
    if re.fullmatch(r"1[3-9]\d{9}", normalized):
        return "格式通过"
    if re.fullmatch(r"0\d{2,3}\d{7,8}", normalized):
        return "格式通过"
    if re.fullmatch(r"4\d{2}\d{3}\d{4}", normalized):
        return "格式通过"
    return "格式不通过"


def phone_candidates(text: str) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    for match in PHONE_RE.findall(text or ""):
        normalized = normalize_phone(match)
        if validate_phone(normalized) == "格式通过" and normalized not in seen:
            seen.add(normalized)
            values.append(match.strip(" .,:;，。；"))
    return values


def qualify_text(text: str, topic: str = "") -> tuple[str, str]:
    content = str(text or "")
    lowered = content.casefold()
    competitor = next((term for term in COMPETITOR_TERMS if term.casefold() in lowered), "")
    if competitor:
        return "排除", f"公开信息显示企业提供同行服务：{competitor}"
    terms = list(EXPORT_TERMS)
    if topic.strip():
        terms.append(topic.strip())
    hits = [term for term in terms if term.casefold() in lowered]
    if hits:
        return "通过", f"发现业务相关信号：{'、'.join(dict.fromkeys(hits[:5]))}"
    if any(term in content for term in MANUFACTURER_TERMS):
        return "通过", "公开信息显示为生产/供应企业，可能存在国际物流需求"
    return "待判断", "暂未发现明确的外贸、进出口或生产供应信号"


def _mock_leads(topic: str, region: str, count: int, run_key: str = "") -> list[Lead]:
    now = now_iso()
    leads: list[Lead] = []
    prefix = re.sub(r"[^\w\u4e00-\u9fff]+", "", topic)[:12] or "外贸"
    seed = abs(hash(run_key)) % 9000
    for index in range(max(0, count)):
        number = seed + index + 1
        phone = f"138{number:08d}"[-11:]
        domain = f"mock-{number}.example.test"
        leads.append(Lead(
            company_name=f"测试{prefix}企业{number}",
            phone_raw=phone,
            phone_normalized=normalize_phone(phone),
            website=f"https://{domain}/",
            website_domain=domain,
            location=region or "全国",
            industry=topic,
            discovery_channel="mock_test",
            discovery_source_url=f"https://{domain}/about",
            contact_source_url=f"https://{domain}/contact",
            business_evidence="测试数据：公开网页示例包含外贸、进出口业务信号；不是真实客户线索。",
            qualification_reason="测试数据通过基础相关性判断",
            collected_at=now,
            updated_at=now,
        ))
    return leads


BLOCKED_DOMAINS = (
    # 社交与内容平台
    "facebook.com", "instagram.com", "linkedin.com", "tiktok.com", "youtube.com", "x.com", "twitter.com",
    "douyin.com", "weibo.com", "xiaohongshu.com", "zhihu.com", "bilibili.com", "kuaishou.com",
    "cnblogs.com", "csdn.net", "sohu.com", "163.com", "sina.com.cn", "qq.com", "toutiao.com",
    "ifeng.com", "cctv.com", "people.com.cn", "xinhuanet.com", "chinanews.com", "thepaper.cn",
    # 搜索引擎与招聘站
    "baidu.com", "so.com", "sogou.com", "bing.com", "google.com", "360.cn",
    "jobui.com", "liepin.com", "zhaopin.com", "58.com", "51job.com", "job5156.com",
    "ganji.com", "lagou.com", "zhipin.com", "yingjiesheng.com", "shixiseng.com",
    # B2B 平台、企业信息聚合站、黄页（首期不作为官网来源）
    "made-in-china.com", "1688.com", "alibaba.com", "hc360.com", "china.cn", "b2b168.com",
    "11467.com", "qichamao.com", "qcc.com", "tianyancha.com", "aiqicha.baidu.com",
    "qixin.com", "chinadatastore.cn", "aichangjia.com", "dayinmao.com", "kjb2c.com",
    "gys.cn", "yiwugo.com", "chinaimporters.org", "globalhardwares.com", "hc23.com",
    "amz123.com", "jiandaoyun.com", "chinatoyfair.com", "eeo.com.cn", "chinadaily.com.cn",
    "zgjdsbcyw.com", "yellowurl.cn", "bianmachaxun.com", "tanzhi.cn",
    "cls.cn", "qianzhan.com", "nfnews.com", "007swz.com", "51smt.cn", "cnfa.com.cn",
    "chinadaily.com.cn", "eeo.com.cn", "mingyou360.com", "36kr.com", "kr.com",
    "573job.com", "mmsonline.com.cn", "ukezhitan.com", "wflyyxzrgs.com",
    "164580.com", "cnebuyer.com", "supplierlist.com", "cnal.com", "jdzj.com",
    "china9.cn", "chinaagv.com", "pack168.com", "hangzhou.com.cn", "healthcareexpo.cn",
    "cifshanghai.com", "mdtc.org.cn",
)


def _blocked_domain(url: str) -> bool:
    domain = normalize_domain(url)
    if not domain or domain.endswith((".pdf", ".xlsx", ".xls", ".doc", ".docx", ".zip")):
        return True
    if re.search(r"\.(gov|edu)\.", domain) or domain.endswith((".gov.cn", ".edu.cn", ".org.cn")):
        return True
    if re.search(r"(^|[.-])(expo|fair|exhibition|expocentre|tradefair)([.-]|$)", domain):
        return True
    return any(domain == item or domain.endswith("." + item) for item in BLOCKED_DOMAINS)


_LAST_SEARCH_AT = 0.0


def search_web(query: str, count: int = 20, offset: int = 0) -> list[dict[str, str]]:
    global _LAST_SEARCH_AT
    key = os.getenv("BRAVE_SEARCH_API_KEY", "").strip()
    if not key:
        raise RuntimeError("未配置 BRAVE_SEARCH_API_KEY，无法执行真实采集。")
    interval = float(os.getenv("CRM_SEARCH_INTERVAL", "1.0") or 1.0)
    for attempt in range(3):
        wait = interval - (time.time() - _LAST_SEARCH_AT)
        if wait > 0:
            time.sleep(wait)
        _LAST_SEARCH_AT = time.time()
        request_params = {
            "q": query, "count": min(max(count, 1), 20),
            "offset": min(max(offset, 0), 9), "country": "CN", "search_lang": "zh-hans",
        }
        response = _deadline_call(
            lambda: requests.get(
                "https://api.search.brave.com/res/v1/web/search",
                params=request_params,
                headers={**HEADERS, "Accept": "application/json", "X-Subscription-Token": key},
                timeout=20,
            ),
            30,
        )
        if response is None:
            raise RuntimeError("搜索请求超时")
        if response.status_code == 429:
            time.sleep(3 * (attempt + 1))
            continue
        response.raise_for_status()
        results: list[dict[str, str]] = []
        for item in response.json().get("web", {}).get("results", []):
            url = normalize_url(str(item.get("url", "")))
            if url and not _blocked_domain(url):
                results.append({"url": url, "title": str(item.get("title", "")), "description": str(item.get("description", ""))})
        return results
    raise RuntimeError("搜索服务限流，请稍后重试。")


_ROBOTS_CACHE: dict[str, bool] = {}


def _robots_allowed(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if host in _ROBOTS_CACHE:
        return _ROBOTS_CACHE[host]
    robots_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/robots.txt", "", ""))
    allowed = True
    try:
        response = _deadline_call(lambda: requests.get(robots_url, headers=HEADERS, timeout=5), 7)
        if response is not None and response.status_code < 400:
            parser = urllib.robotparser.RobotFileParser(robots_url)
            parser.parse(response.text.splitlines())
            allowed = parser.can_fetch(HEADERS["User-Agent"], url)
    except requests.RequestException:
        allowed = True
    _ROBOTS_CACHE[host] = allowed
    return allowed


def _decode_html(response: requests.Response) -> str | None:
    content_type = (response.headers.get("content-type") or "").lower()
    if content_type and not any(kind in content_type for kind in ("text/html", "application/xhtml", "text/plain")):
        return None
    raw = response.content[:1_000_000]
    declared = None
    match = re.search(rb'charset\s*=\s*["\']?([\w-]+)', raw[:4096], re.I)
    if match:
        declared = match.group(1).decode("ascii", "ignore")
    for encoding in (declared, response.encoding, "utf-8", "gb18030"):
        if not encoding:
            continue
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _fetch_page(url: str) -> tuple[str, PageParser] | None:
    if not _robots_allowed(url):
        return None
    timeout = float(os.getenv("CRM_FETCH_TIMEOUT", "8") or 8)
    candidates = [url]
    if url.startswith("https://"):
        candidates.append("http://" + url.removeprefix("https://"))
    for candidate in candidates:
        try:
            response = _deadline_call(
                lambda: requests.get(candidate, headers=HEADERS, timeout=timeout, allow_redirects=True),
                timeout + 3,
            )
            if response is None:
                continue
            response.raise_for_status()
            if len(response.content) > 1_000_000:
                continue
            text = _decode_html(response)
            if text is None:
                continue
            parser = PageParser()
            parser.feed(text)
            return re.sub(r"\s+", " ", " ".join(parser.text)).strip(), parser
        except requests.RequestException:
            continue
    return None


def _contact_links(parser: PageParser, base_url: str) -> list[str]:
    scored: list[tuple[int, str]] = []
    for href, label in parser.links:
        url = urllib.parse.urljoin(base_url, href or "")
        if not url.startswith(("http://", "https://")):
            continue
        score = sum(term.casefold() in f"{url} {label}".casefold() for term in ("contact", "联系我们", "联系方式", "sales", "business", "export"))
        if score:
            scored.append((score, url))
    return list(dict.fromkeys(url for _, url in sorted(scored, reverse=True)))[:2]


def _valid_company_name(name: str) -> bool:
    return (
        len(name) >= 6
        and any(marker in name for marker in LOCATION_MARKERS)
        and not any(term in name for term in (
            "大全", "名录", "排名", "招聘", "工商", "信用", "企查", "黄页",
            "信息网", "产业网", "最新", "地区", "公告", "名单", "企业名称",
        ))
    )


def _company_name(title: str) -> str:
    best = ""
    for segment in re.split(r"[-_|—–,，:：\s]+", title or ""):
        cleaned = re.sub(r"\s+", "", segment)
        for match in COMPANY_NAME_RE.finditer(cleaned):
            name = match.group(0).strip(" -_|—·")
            if _valid_company_name(name) and len(name) > len(best):
                best = name
    return best[:160]


def _copyright_name(text: str) -> str:
    for match in COPYRIGHT_NAME_RE.finditer(text or ""):
        name = match.group(1).strip(" -_|—·")
        if _valid_company_name(name):
            return name[:160]
    return ""




AI_REVIEW_PROMPT = """你是外贸线索审核助手。只依据下面提供的网页文本判断，不要使用外部知识，不要编造任何信息。
判断三件事：
1. 这是不是中国企业自己的官网或官方页面？排除 B2B 平台、企业目录、黄页、招聘、新闻资讯、展会、政府、协会，以及物流/货代/报关/供应链服务商。
2. 如果是企业官网，提取企业全称。企业名必须逐字出现在给定文本中，否则留空字符串。
3. 相关性：pass=外贸/进出口企业，或制造商、工厂、供应商（可能有国际物流需求）；exclude=同行服务商或明确不相关；pending=无法判断。
只输出 JSON，不要输出其他内容：
{"is_company_site": true 或 false, "company_name": "企业全称或空字符串", "relevance": "pass 或 exclude 或 pending", "reason": "不超过30字"}"""

AI_LOCK = threading.Lock()

def _deadline_call(fn, seconds: float, default: Any = None) -> Any:
    """给阻塞网络调用加硬截止时间，避免慢响应拖死整轮。"""
    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["value"] = fn()
        except BaseException:
            pass

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join(seconds)
    return box.get("value", default)



def ai_enabled() -> bool:
    return os.getenv("AI_ENABLED", "0").strip().lower() in {"1", "true", "on", "yes"}


def _ai_review(title: str, description: str, text: str, topic: str, budget: dict[str, Any] | None) -> dict[str, Any] | None:
    """让模型复核规则无法确定的页面。模型只能判断和摘取企业名，不能提供联系方式。"""
    if not ai_enabled() or not budget:
        return None
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        return None
    with AI_LOCK:
        if budget.get("calls", 0) >= budget.get("limit", 0):
            return None
        budget["calls"] = budget.get("calls", 0) + 1
    base = (os.getenv("OPENAI_BASE_URL", "").strip().rstrip("/") or "https://api.openai.com/v1")
    model = os.getenv("OPENAI_MODEL", "").strip() or "gpt-4o-mini"
    user = (
        f"行业关键词：{topic or '外贸'}\n"
        f"网页标题：{title[:200]}\n"
        f"搜索摘要：{description[:300]}\n"
        f"网页文本：{text[:2500]}"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": AI_REVIEW_PROMPT},
            {"role": "user", "content": user},
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    ai_timeout = float(os.getenv("AI_TIMEOUT", "20") or 20)

    def do_post() -> Any:
        response = requests.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
            timeout=ai_timeout,
        )
        if response.status_code == 400:
            payload.pop("response_format", None)
            response = requests.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=ai_timeout,
            )
        return response

    try:
        response = _deadline_call(do_post, ai_timeout + 3)
        if response is None:
            return None
        response.raise_for_status()
        data = response.json()
        usage = data.get("usage") or {}
        with AI_LOCK:
            budget["tokens"] = budget.get("tokens", 0) + int(usage.get("total_tokens", 0) or 0)
        content = str((data.get("choices") or [{}])[0].get("message", {}).get("content", ""))
        match = re.search(r"\{.*\}", content, re.S)
        review = json.loads(match.group(0)) if match else {}
    except Exception:
        return None
    if not isinstance(review, dict):
        return None
    name = str(review.get("company_name", "")).strip()
    haystack = f"{title} {description} {text}"
    if name and name not in haystack:
        name = ""
    relevance = str(review.get("relevance", "pending")).strip().lower()
    if relevance not in {"pass", "exclude", "pending"}:
        relevance = "pending"
    return {
        "is_company_site": bool(review.get("is_company_site")),
        "company_name": name,
        "relevance": relevance,
        "reason": str(review.get("reason", "")).strip()[:120],
    }

def _extract_lead(result: dict[str, str], topic: str, channel: str, ai_budget: dict[str, Any] | None = None) -> tuple[Lead | None, str]:
    url = normalize_url(result["url"]) or result["url"]
    path = urllib.parse.urlsplit(url).path.lower()
    if re.search(r"/(news|article|blog|zixun|ask|qa|wiki|baike|report|epaper|post|exhibitor|exhibition|directory|listings?)(/|$|[-_.])", path):
        return None, "article_page"
    page = _fetch_page(url)
    if not page:
        return None, "fetch_failed"
    text, parser = page
    title = (" ".join(parser.title_text).strip() or result.get("title", "")).strip()
    if any(term in f"{title} {result.get('title', '')}" for term in LISTING_TERMS):
        return None, "listing_page"
    if len(text) < 150:
        return None, "thin_page"
    if any(term.casefold() in title.casefold() for term in TITLE_SERVICE_TERMS):
        return None, "service_provider"
    company = _company_name(title) or _copyright_name(text)
    evidence = " ".join(part for part in (result.get("title", ""), result.get("description", ""), text[:3000]) if part)
    qualification, reason = qualify_text(evidence, topic)
    if ai_enabled() and ai_budget and (not company or qualification == "待判断"):
        review = _ai_review(title, result.get("description", ""), text, topic, ai_budget)
        if review:
            if review.get("company_name"):
                company = review["company_name"]
            if review.get("relevance") == "exclude":
                return None, "excluded"
            if review.get("is_company_site") is False:
                return None, "ai_not_company"
            if review.get("relevance") == "pass" and company:
                qualification, reason = "通过", f"AI 复核：{review.get('reason') or '相关性通过'}"
    if not company:
        return None, "no_company_name"
    if qualification != "通过":
        return None, "excluded" if qualification == "排除" else "unqualified"
    phone_values = phone_candidates(evidence)
    contact_url = url
    if not phone_values:
        for candidate_url in _contact_links(parser, url):
            contact_page = _fetch_page(candidate_url)
            if contact_page:
                contact_text, _ = contact_page
                evidence = f"{evidence} {contact_text[:2000]}"
                phone_values = phone_candidates(contact_text)
                if phone_values:
                    contact_url = candidate_url
                    break
    if not phone_values:
        return None, "no_phone"
    emails = [item for item in EMAIL_RE.findall(evidence) if not item.lower().endswith((".png", ".jpg"))]
    return Lead(
        company_name=company,
        phone_raw=phone_values[0],
        phone_normalized=normalize_phone(phone_values[0]),
        website=url,
        website_domain=normalize_domain(url),
        business_email=emails[0] if emails else "",
        industry=topic,
        discovery_channel=channel,
        discovery_source_url=url,
        contact_source_url=contact_url,
        business_evidence=evidence[:4000],
        qualification_status="通过",
        qualification_reason=reason,
        collected_at=now_iso(),
        updated_at=now_iso(),
    ), "ok"


def plan_queries(topic: str, region: str = "全国", round_index: int = 0, limit: int = 6,
                 exclude: set[str] | None = None) -> list[str]:
    """模板兜底查询，AI 规划失败时使用。"""
    base = (topic or "").strip()
    industries: list[str] = []
    if base and base not in GENERIC_TOPICS:
        industries.append(base)
    industries.extend(item for item in INDUSTRY_POOL if item not in base)
    region = (region or "全国").strip()
    cities = [region] if region and region != "全国" else list(CITY_POOL)
    pool: list[str] = []
    for city in cities:
        for industry in industries[:14]:
            pool.append(f"{city} {industry} 厂家 出口 公司简介")
            pool.append(f"{city} {industry} 有限公司 官网")
            pool.append(f"{city} {industry} 外贸 厂家 公司简介")
    random.Random(f"{base}|{region}|{round_index}").shuffle(pool)
    return [query for query in dict.fromkeys(pool) if query not in (exclude or set())][:limit]


AI_QUERIES_PROMPT = """你是外贸线索采集系统的搜索策略助手。根据任务关键词和地区，生成新的中文搜索查询，用于发现中国外贸/进出口企业、制造商、工厂、供应商的官方网站。
硬性要求：
1. 每条查询必须包含一个具体城市或省份（例如：深圳、东莞、宁波、义乌、佛山、青岛、苏州）。
2. 查询结构建议为“城市 + 行业/产品 + 角色词”，角色词用：厂家、有限公司、公司简介、官网、出口。
3. 覆盖不同城市和不同行业，不要只替换一个词。
4. 不要使用“中国”“供应商平台”“B2B”“阿里巴巴”“1688”“黄页”“名录”“展会”“招聘”等泛词。
5. 不要重复“已用查询”。
6. 每条 5 到 25 个汉字。
示例：东莞 五金 厂家 公司简介；宁波 文具 有限公司 官网；佛山 陶瓷 出口 厂家。
只输出 JSON：{"queries": ["查询1", "查询2"]}"""


def ai_plan_queries(topic: str, region: str, used: list[str], limit: int,
                    budget: dict[str, Any] | None) -> list[str]:
    """让模型基于“已用查询”生成新的查询，避免每轮从头重复。"""
    if not ai_enabled() or not budget:
        return []
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        return []
    with AI_LOCK:
        if budget.get("calls", 0) >= budget.get("limit", 0):
            return []
        budget["calls"] = budget.get("calls", 0) + 1
    base = (os.getenv("OPENAI_BASE_URL", "").strip().rstrip("/") or "https://api.openai.com/v1")
    model = os.getenv("OPENAI_MODEL", "").strip() or "gpt-4o-mini"
    user = (
        f"任务关键词：{topic}\n地区：{region}\n已用查询（不要重复）：\n"
        + "\n".join(used[-60:])
        + f"\n请生成 {limit} 条新查询。"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": AI_QUERIES_PROMPT},
            {"role": "user", "content": user},
        ],
        "temperature": 0.7,
    }
    ai_timeout = float(os.getenv("AI_TIMEOUT", "20") or 20)
    try:
        response = _deadline_call(
            lambda: requests.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=ai_timeout,
            ),
            ai_timeout + 3,
        )
        if response is None:
            return []
        response.raise_for_status()
        data = response.json()
        usage = data.get("usage") or {}
        with AI_LOCK:
            budget["tokens"] = budget.get("tokens", 0) + int(usage.get("total_tokens", 0) or 0)
        content = str((data.get("choices") or [{}])[0].get("message", {}).get("content", ""))
        match = re.search(r"\{.*\}", content, re.S)
        payload_json = json.loads(match.group(0)) if match else {}
        raw = payload_json.get("queries", []) if isinstance(payload_json, dict) else []
    except Exception:
        return []
    values: list[str] = []
    banned = ("中国供应商", "阿里巴巴", "1688", "黄页", "名录", "展会", "招聘", "B2B", "平台")
    for item in raw if isinstance(raw, list) else []:
        query = re.sub(r"\s+", " ", str(item)).strip()
        if not 5 <= len(query) <= 40 or query in used or query in values:
            continue
        if any(word in query for word in banned):
            continue
        if not any(city in query for city in CITY_POOL):
            continue
        values.append(query)
    return values[:limit]


def collect_for_queries(
    queries: list[str],
    topic: str,
    region: str = "全国",
    max_results: int = 10,
    exclude_domains: set[str] | None = None,
    ai_budget: dict[str, Any] | None = None,
) -> tuple[list[Lead], dict[str, Any]]:
    """按给定查询采集。返回线索、统计，以及每条查询带来的新增线索数。"""
    mode = os.getenv("LOCAL_AGENT_MODE", "mock").strip().lower()
    if mode == "mock":
        leads = _mock_leads(topic, region, max_results, "|".join(queries))
        for lead in leads:
            lead.source_query = queries[0] if queries else ""
        return leads, {
            "mode": "mock", "model": "mock", "search_queries": queries,
            "search_results": len(leads), "pages_fetched": len(leads), "qualified_count": len(leads),
            "contactable_count": len(leads), "rejected_count": 0, "phone_invalid_count": 0,
            "reject_reasons": {}, "ai_calls": 0, "ai_tokens": 0,
            "fetched_domains": [lead.website_domain for lead in leads],
        }
    if mode not in {"live", "brave"}:
        raise RuntimeError("LOCAL_AGENT_MODE 只能是 mock 或 live。")
    results: list[dict[str, str]] = []
    for query in queries:
        for item in search_web(query, 20):
            results.append({**item, "query": query})
        if len(results) >= int(os.getenv("CRM_CANDIDATES_PER_ROUND", "80")) * 3:
            break
    exclude = exclude_domains or set()
    unique: dict[str, dict[str, str]] = {}
    for result in results:
        domain = normalize_domain(result["url"])
        if domain in exclude or not domain:
            continue
        unique.setdefault(domain, result)
    candidate_limit = min(
        int(os.getenv("CRM_CANDIDATES_PER_ROUND", "80")),
        max(20, max_results * 6),
    )
    candidates = list(unique.values())[:candidate_limit]
    channel = "brave_search"
    ai_start = dict(ai_budget or {})
    leads: list[Lead] = []
    reasons: Counter[str] = Counter()
    query_yields: Counter[str] = Counter()
    fetched_domains: list[str] = []
    workers = max(1, min(int(os.getenv("CRM_FETCH_CONCURRENCY", "8")), 12))
    chunk_size = max(workers, workers * 2)
    round_deadline = time.monotonic() + float(os.getenv("CRM_ROUND_TIMEOUT", "240") or 240)
    with futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for offset in range(0, len(candidates), chunk_size):
            if len(leads) >= max_results or time.monotonic() > round_deadline:
                break
            job_map = {
                pool.submit(_extract_lead, result, topic, channel, ai_budget): result
                for result in candidates[offset:offset + chunk_size]
            }
            for job in futures.as_completed(job_map):
                lead, reason = job.result()
                reasons[reason] += 1
                source = job_map[job]
                if reason != "fetch_failed":
                    fetched_domains.append(normalize_domain(source["url"]))
                if lead:
                    lead.source_query = source.get("query", "")
                    query_yields[lead.source_query] += 1
                    leads.append(lead)
    qualified = reasons["ok"] + reasons["no_phone"]
    pages_fetched = sum(count for reason, count in reasons.items() if reason != "fetch_failed")
    ai_calls = int((ai_budget or {}).get("calls", 0)) - int(ai_start.get("calls", 0))
    ai_tokens = int((ai_budget or {}).get("tokens", 0)) - int(ai_start.get("tokens", 0))
    model = os.getenv("OPENAI_MODEL", "").strip()
    return leads, {
        "mode": "live",
        "model": ("rules" + (f"+{model}" if ai_calls and model else "")) if ai_calls else "rule_collector",
        "ai_calls": ai_calls, "ai_tokens": ai_tokens,
        "search_queries": queries,
        "search_results": len(results),
        "candidates": len(candidates),
        "pages_fetched": pages_fetched,
        "qualified_count": qualified,
        "contactable_count": len(leads),
        "rejected_count": len(candidates) - reasons["ok"],
        "phone_invalid_count": reasons["no_phone"],
        "reject_reasons": dict(reasons),
        "fetched_domains": fetched_domains,
        "query_yields": dict(query_yields),
    }


EXPORT_COLUMNS = [
    ("id", "线索 ID"), ("company_name", "企业名称"), ("phone_raw", "联系电话"),
    ("phone_normalized", "标准化电话"), ("phone_validation_status", "电话格式状态"),
    ("website", "企业官网"), ("discovery_channel", "发现渠道"),
    ("discovery_source_url", "企业来源 URL"), ("contact_source_url", "电话来源 URL"),
    ("business_evidence", "业务证据"), ("qualification_status", "相关性状态"),
    ("qualification_reason", "相关性说明"), ("contact_status", "联系状态"),
    ("contact_result", "联系结果"), ("contact_result_custom", "自定义结果"),
    ("contact_note", "联系备注"), ("collected_at", "采集时间"), ("updated_at", "更新时间"),
]


def _rows_from_leads(leads: Iterable[Lead | dict[str, Any]]) -> list[dict[str, Any]]:
    return [item.to_dict() if isinstance(item, Lead) else dict(item) for item in leads]


def export_csv(leads: Iterable[Lead | dict[str, Any]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([label for _, label in EXPORT_COLUMNS])
    for row in _rows_from_leads(leads):
        writer.writerow([row.get(key, "") for key, _ in EXPORT_COLUMNS])
    return output.getvalue().encode("utf-8-sig")


def _column_name(index: int) -> str:
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _xlsx_cell(value: Any, ref: str) -> str:
    text = xml_escape(str(value if value is not None else ""))
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


def export_xlsx(leads: Iterable[Lead | dict[str, Any]], topic: str = "", region: str = "") -> Path:
    rows = _rows_from_leads(leads)
    output_dir = ROOT / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"线索导出-{datetime.now().strftime('%Y%m%d-%H%M%S')}.xlsx"
    values = [[label for _, label in EXPORT_COLUMNS]] + [[row.get(key, "") for key, _ in EXPORT_COLUMNS] for row in rows]
    sheet_rows = []
    for row_index, row in enumerate(values, 1):
        sheet_rows.append(f'<row r="{row_index}">' + "".join(_xlsx_cell(value, f"{_column_name(col)}{row_index}") for col, value in enumerate(row, 1)) + "</row>")
    worksheet = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + "".join(sheet_rows) + "</sheetData></worksheet>"
    workbook = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="线索" sheetId="1" r:id="rId1"/></sheets></workbook>'
    rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
    root_rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    content_types = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>'
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", rels)
        archive.writestr("xl/worksheets/sheet1.xml", worksheet)
    return path


def parse_import_bytes(filename: str, data: bytes) -> list[dict[str, str]]:
    """解析 CSV 或本程序导出的 XLSX，统一返回中文表头映射的行。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".xlsx" or data[:2] == b"PK":
        return _parse_xlsx_rows(data)
    if suffix and suffix != ".csv":
        raise ValueError("仅支持 CSV 或 XLSX 文件。")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("CSV 文件编码无法识别。")
    rows = list(csv.DictReader(io.StringIO(text)))
    return [{str(key).strip(): str(value or "").strip() for key, value in row.items() if key is not None} for row in rows]


def _parse_xlsx_rows(data: bytes) -> list[dict[str, str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for item in root.findall("x:si", namespace):
                shared.append("".join(node.text or "" for node in item.findall(".//x:t", namespace)))
        sheet_name = "xl/worksheets/sheet1.xml"
        if sheet_name not in archive.namelist():
            raise ValueError("XLSX 中没有找到第一个工作表。")
        root = ElementTree.fromstring(archive.read(sheet_name))
    namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rows: list[list[str]] = []
    for row in root.findall(".//x:sheetData/x:row", namespace):
        values: dict[int, str] = {}
        for cell in row.findall("x:c", namespace):
            ref = cell.attrib.get("r", "A1")
            column = 0
            for char in ref:
                if char.isalpha():
                    column = column * 26 + ord(char.upper()) - 64
                else:
                    break
            column -= 1
            value_node = cell.find("x:v", namespace)
            inline_node = cell.find("x:is/x:t", namespace)
            value = inline_node.text if inline_node is not None else (value_node.text if value_node is not None else "")
            if cell.attrib.get("t") == "s" and value.isdigit():
                value = shared[int(value)] if int(value) < len(shared) else ""
            values[column] = value or ""
        if values:
            width = max(values) + 1
            rows.append([values.get(index, "") for index in range(width)])
    if not rows:
        return []
    headers = [str(value).strip() for value in rows[0]]
    return [{headers[index]: str(value).strip() for index, value in enumerate(row) if index < len(headers) and headers[index]} for row in rows[1:]]
