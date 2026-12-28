"""Text normalisation, skill recognition and job-post parsing. No model calls here."""

from __future__ import annotations

import html
import re
from functools import lru_cache

from bs4 import BeautifulSoup

# canonical name -> other spellings. Entries starting with "=" match case-sensitively
# because the lower-case word is ordinary English.
SKILLS: dict[str, tuple[str, ...]] = {
    "Python": (),
    "Java": (),
    "JavaScript": ("js", "ecmascript"),
    "TypeScript": (),
    "C++": ("cpp",),
    "C#": ("csharp",),
    "Go": ("golang", "=Go"),
    "Rust": (),
    "Ruby": (),
    "PHP": (),
    "Kotlin": (),
    "Swift": (),
    "Scala": (),
    "R": (),
    "MATLAB": (),
    "Perl": (),
    "Dart": (),
    "Elixir": (),
    "Bash": ("shell scripting",),
    "PowerShell": (),
    "SQL": (),
    "PL/SQL": ("plsql",),
    "HTML": ("html5",),
    "CSS": ("css3",),
    "Sass": ("scss",),
    "Solidity": (),
    "React": ("react.js", "reactjs"),
    "React Native": (),
    "Angular": ("angularjs", "angular.js"),
    "Vue.js": ("vue", "vuejs"),
    "Next.js": ("nextjs",),
    "Svelte": (),
    "Redux": (),
    "jQuery": (),
    "Bootstrap": (),
    "Tailwind CSS": ("tailwind", "tailwindcss"),
    "Node.js": ("=Node", "nodejs"),
    "Express.js": ("expressjs", "=Express"),
    "NestJS": ("nest.js",),
    "Django": (),
    "Django REST Framework": ("drf",),
    "Flask": (),
    "FastAPI": (),
    "Spring Boot": ("springboot",),
    "Spring": ("spring framework",),
    "Hibernate": (),
    "Laravel": (),
    "Ruby on Rails": ("=Rails",),
    ".NET": ("dotnet", ".net core", "asp.net", "asp.net core"),
    "Flutter": (),
    "Android": (),
    "iOS": (),
    "GraphQL": (),
    "REST APIs": ("rest api", "restful", "restful api", "=REST"),
    "gRPC": (),
    "WebSockets": ("websocket",),
    "Microservices": ("microservice", "microservices architecture"),
    "PostgreSQL": ("postgres",),
    "MySQL": (),
    "SQLite": (),
    "MongoDB": ("mongo",),
    "Redis": (),
    "Cassandra": (),
    "DynamoDB": (),
    "Oracle": ("oracle database", "oracle db"),
    "SQL Server": ("mssql", "ms sql"),
    "MariaDB": (),
    "Elasticsearch": ("elastic search",),
    "Neo4j": (),
    "Firebase": (),
    "Supabase": (),
    "Snowflake": (),
    "BigQuery": (),
    "Redshift": (),
    "Databricks": (),
    "AWS": ("amazon web services",),
    "EC2": (),
    "S3": (),
    "AWS Lambda": ("=Lambda",),
    "Azure": ("microsoft azure",),
    "Google Cloud": ("gcp", "google cloud platform"),
    "Docker": (),
    "Kubernetes": ("k8s",),
    "Helm": (),
    "Terraform": (),
    "Ansible": (),
    "CloudFormation": (),
    "Jenkins": (),
    "GitHub Actions": (),
    "GitLab CI": ("gitlab ci/cd",),
    "CircleCI": (),
    "Argo CD": ("argocd",),
    "CI/CD": ("ci cd", "continuous integration", "continuous delivery", "continuous deployment"),
    "Git": (),
    "GitHub": (),
    "GitLab": (),
    "Bitbucket": (),
    "Linux": (),
    "Unix": (),
    "Nginx": (),
    "Prometheus": (),
    "Grafana": (),
    "Datadog": (),
    "New Relic": (),
    "Splunk": (),
    "OpenTelemetry": (),
    "Sentry": (),
    "Kafka": ("apache kafka",),
    "RabbitMQ": (),
    "Celery": (),
    "SQS": (),
    "Airflow": ("apache airflow",),
    "dbt": (),
    "Spark": ("apache spark", "pyspark"),
    "Hadoop": (),
    "Hive": (),
    "Flink": (),
    "ETL": ("elt", "etl pipelines"),
    "Data Modeling": ("data modelling",),
    "Data Warehousing": ("data warehouse",),
    "Pandas": (),
    "NumPy": (),
    "SciPy": (),
    "scikit-learn": ("sklearn", "scikit learn"),
    "TensorFlow": (),
    "PyTorch": (),
    "Keras": (),
    "XGBoost": (),
    "OpenCV": (),
    "Hugging Face": ("huggingface",),
    "LangChain": (),
    "LangGraph": (),
    "LlamaIndex": (),
    "CrewAI": (),
    "AutoGen": (),
    "Machine Learning": ("ml",),
    "Deep Learning": (),
    "NLP": ("natural language processing",),
    "Computer Vision": (),
    "Generative AI": ("genai", "gen ai"),
    "LLMs": ("llm", "large language models", "large language model"),
    "RAG": ("retrieval augmented generation",),
    "AI Agents": ("agentic ai", "ai agent", "agentic"),
    "Prompt Engineering": (),
    "Fine-tuning": ("fine tuning", "finetuning"),
    "Vector Databases": ("vector database", "vector db"),
    "Pinecone": (),
    "FAISS": (),
    "Weaviate": (),
    "ChromaDB": (),
    "OpenAI API": ("openai",),
    "MLOps": (),
    "MLflow": (),
    "Kubeflow": (),
    "SageMaker": (),
    "Vertex AI": (),
    "Statistics": ("statistical analysis",),
    "A/B Testing": ("ab testing",),
    "Tableau": (),
    "Power BI": ("powerbi",),
    "Looker": (),
    "Excel": ("microsoft excel", "ms excel", "advanced excel"),
    "Google Analytics": ("ga4",),
    "Selenium": (),
    "Playwright": (),
    "Cypress": (),
    "Jest": (),
    "PyTest": (),
    "JUnit": (),
    "Postman": (),
    "JMeter": (),
    "Appium": (),
    "TestNG": (),
    "Cucumber": (),
    "Test Automation": ("automation testing", "automated testing"),
    "Manual Testing": (),
    "API Testing": (),
    "Web Scraping": (),
    "OAuth": ("oauth2", "oauth 2.0"),
    "JWT": (),
    "System Design": (),
    "Distributed Systems": ("distributed system",),
    "Data Structures": (),
    "Object-Oriented Programming": ("oop", "object oriented programming"),
    "Design Patterns": (),
    "Agile": (),
    "Scrum": (),
    "Kanban": (),
    "Jira": (),
    "Confluence": (),
    "Figma": (),
    "Adobe XD": (),
    "Photoshop": (),
    "Illustrator": (),
    "UI/UX Design": ("ui/ux", "ux design", "ui design"),
    "Wireframing": (),
    "SEO": ("search engine optimization",),
    "SEM": (),
    "Google Ads": (),
    "Content Marketing": (),
    "Salesforce": (),
    "HubSpot": (),
    "CRM": (),
    "SAP": (),
    "Tally": (),
    "ServiceNow": (),
    "Product Management": (),
    "Project Management": (),
    "Stakeholder Management": (),
    "Business Analysis": (),
    "Financial Modeling": ("financial modelling",),
    "Penetration Testing": ("pentesting",),
    "SIEM": (),
    "Cybersecurity": ("cyber security", "information security"),
    "Blockchain": (),
    "Unity": (),
    "Unreal Engine": (),
    "Embedded Systems": (),
    "IoT": (),
}
# Names that are also everyday words: matched only when capitalised.
_CASED = {
    "Go",
    "R",
    "Swift",
    "Rust",
    "Spring",
    "Spark",
    "Excel",
    "Unity",
    "S3",
    "Helm",
    "Hive",
    "Dart",
    "Oracle",
    "Tally",
}
# What must not follow, to rule out "Go-to-market", "Spring 2024", "Excel in" and "R&D".
_NOT_AFTER = {"Go": r"(?![\s-]*to\b)", "Spring": r"(?!\s+\d{4})", "Excel": r"(?!\s+(?:in|at)\b)", "R": r"(?!\s?&)"}

_ALIAS = {a.lstrip("=").lower(): canon for canon, aliases in SKILLS.items() for a in (canon, *aliases)}


def _pattern(term: str) -> str:
    body = re.escape(term).replace(r"\ ", r"[\s\-]+")
    # The tail stops "C" matching "C++" and "C#".
    return rf"(?<![A-Za-z0-9_]){body}(?![A-Za-z0-9_+#]){_NOT_AFTER.get(term, '')}"


@lru_cache(maxsize=8192)
def term_regexes(term: str) -> tuple[re.Pattern[str], ...]:
    term = term.strip()
    canon = _ALIAS.get(term.lower())
    loose: list[str] = []
    cased: list[str] = []
    if canon:
        for alias in (canon, *SKILLS[canon]):
            if alias.startswith("="):
                cased.append(alias[1:])
            else:
                (cased if alias in _CASED else loose).append(alias)
    elif len(term) <= 2:
        cased.append(term)
    else:
        loose += [term, term[:-1] if term.lower().endswith("s") else term + "s"]
    out = [re.compile("|".join(map(_pattern, loose)), re.I)] if loose else []
    if cased:
        out.append(re.compile("|".join(map(_pattern, cased))))
    return tuple(out)


def has_term(text: str, term: str) -> bool:
    return bool(term.strip()) and any(rx.search(text) for rx in term_regexes(term))


def canonical(term: str) -> str:
    term = term.strip()
    return _ALIAS.get(term.lower(), term)


def find_skills(text: str) -> list[str]:
    return [name for name in SKILLS if has_term(text, name)]


# --- cleaning --------------------------------------------------------------------------------
def html_to_text(markup: str) -> str:
    """HTML (or escaped HTML) to readable text that keeps lists and paragraphs."""
    if not markup:
        return ""
    if "&lt;" in markup and "<" not in markup:
        markup = html.unescape(markup)
    if "<" not in markup:
        return squeeze(html.unescape(markup))
    soup = BeautifulSoup(markup, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()
    for a in soup.find_all("a", href=True):  # an address behind "email us" is still a published address
        target = re.sub(r"^mailto:|\?.*$", "", a["href"].strip(), flags=re.I)
        contact = a["href"].lower().startswith("mailto:") or "linkedin.com/in/" in target
        if contact and target and target.lower() not in a.get_text().lower():
            a.append(f" ({target})")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for li in soup.find_all("li"):
        li.insert(0, "\n- ")
    for block in soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "tr", "section"]):
        block.append("\n")
    return squeeze(soup.get_text())


def squeeze(text: str) -> str:
    text = text.replace("\xa0", " ").replace("\u200b", "").replace("\r", "").replace("\x00", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n-\s*\n+", "\n- ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_SUFFIX = re.compile(
    r"\b(private|pvt|limited|ltd|inc|incorporated|llc|llp|gmbh|corp|corporation|co|plc|technologies|technology|"
    r"solutions|software|labs|india|group|ag|bv|sa|sas)\b"
)


def company_key(name: str) -> str:
    base = re.sub(r"\s+", " ", re.sub(r"[^\w ]+", " ", name.lower().replace("&", " and "))).strip()
    return re.sub(r"\s+", " ", _SUFFIX.sub(" ", base)).strip() or base


def title_key(title: str) -> str:
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title.lower())
    t = re.sub(r"\b(remote|hybrid|onsite|on-site|full[- ]time|urgent|hiring|immediate joiners?)\b", " ", t)
    t = re.sub(r"\bsr\b\.?", "senior", t)
    t = re.sub(r"\bjr\b\.?", "junior", t)
    return re.sub(r"[^\w+#.]+", " ", t).strip() or title.lower().strip()


# --- experience, salary, work mode -----------------------------------------------------------
_YEARS = r"(?:years?|yrs?)"
_RANGE = re.compile(rf"(\d{{1,2}}(?:\.\d)?)\s*\+?\s*(?:-|–|—|to)\s*(\d{{1,2}}(?:\.\d)?)\s*\+?\s*{_YEARS}", re.I)
_MIN = re.compile(rf"(\d{{1,2}}(?:\.\d)?)\s*\+?\s*{_YEARS}(?!\s*(?:old|ago|in business|anniversary))", re.I)
_EMPLOYER_AGE = re.compile(r"\b(?:we have|we've|our|founded|company|with over|for over)\b.{0,40}$", re.I)


def parse_experience(text: str) -> tuple[float | None, float | None]:
    """Years of experience asked for, from the first line that talks about experience."""
    for line in text.splitlines():
        if not re.search(r"experien|\byrs\b|years? (?:of|in|with|working|as)|\byoe\b", line, re.I):
            continue
        if m := _RANGE.search(line):
            low, high = float(m[1]), float(m[2])
            if low <= high <= 40:
                return low, high
        for m in _MIN.finditer(line):
            # "We have 25 years of experience" describes the employer.
            if float(m[1]) <= 20 and not _EMPLOYER_AGE.search(line[: m.start()]):
                return float(m[1]), None
    return None, None


_CUR = {
    "₹": "INR",
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "inr": "INR",
    "rs": "INR",
    "usd": "USD",
    "eur": "EUR",
    "gbp": "GBP",
}
_SIGN = r"₹|\$|€|£|\binr|\brs\.?|\busd|\beur|\bgbp"
_LPA = re.compile(
    r"(\d{1,3}(?:\.\d+)?)\s*(?:lpa|lakhs?|lacs?)?\s*(?:-|–|to)\s*(?:₹\s*)?(\d{1,3}(?:\.\d+)?)\s*(?:lpa|lakhs?|lacs?)",
    re.I,
)
_MONEY = re.compile(
    rf"({_SIGN})\s*(\d[\d,]*(?:\.\d+)?)\s*(k\b)?\s*(?:-|–|—|to)\s*(?:{_SIGN})?\s*(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", re.I
)


def parse_salary(text: str) -> tuple[float | None, float | None, str]:
    """A yearly salary range, or nothing. Hourly and implausible figures are ignored."""
    if m := _LPA.search(text):
        if float(m[1]) <= float(m[2]):
            return float(m[1]) * 1e5, float(m[2]) * 1e5, "INR"
    for m in _MONEY.finditer(text):
        tail = text[m.end() : m.end() + 25].lower()
        if re.search(r"hour|/hr|per day|/day|million|billion|crore|^\s*(?:m|bn|b)\b", tail):
            continue
        low, high = float(m[2].replace(",", "")), float(m[4].replace(",", ""))
        if m[3] or m[5]:
            low, high = (v * 1000 if v < 1000 else v for v in (low, high))
        currency = _CUR[m[1].lower().rstrip(".")]
        if re.search(r"month|/mo", tail):
            low, high = low * 12, high * 12
        if (100_000 if currency == "INR" else 10_000) <= low <= high:
            return low, high, currency
    return None, None, ""


def salary_label(low: float | None, high: float | None, currency: str) -> str:
    """Yearly pay in the units people use for that currency: ₹12–18 lakh, $135k–155k."""
    vals = list(dict.fromkeys(v for v in (low, high) if v))
    if not vals:
        return ""
    if currency == "INR":
        scale, unit, sign = (1e7, " crore", "₹") if min(vals) >= 1e7 else (1e5, " lakh", "₹")
        return f"{sign}{'–'.join(f'{v / scale:.4g}' for v in vals)}{unit} a year"
    sign = {"USD": "$", "EUR": "€", "GBP": "£"}.get(currency, f"{currency} ")
    return f"{sign}{'–'.join(f'{v / 1000:.4g}k' for v in vals)} a year"


def infer_work_mode(location: str, title: str, description: str) -> str:
    head = f"{location} {title}".lower()
    if "hybrid" in head:
        return "hybrid"
    if re.search(r"\bremote\b|anywhere|work from home|\bwfh\b", head):
        return "remote"
    body = description[:5000].lower()
    if re.search(
        r"\bhybrid (?:work|role|model|setup|schedule|position)|\d days? (?:a|per) week (?:in|from|at) (?:the |our )?office",
        body,
    ):
        return "hybrid"
    if re.search(r"fully remote|100% remote|remote[- ]first|(?:this is a|role is|position is) (?:fully )?remote", body):
        return "remote"
    if re.search(r"\bon-?site\b|work from office|\bwfo\b|\bin[- ]office\b", body):
        return "onsite"
    return ""


# --- contact details -------------------------------------------------------------------------
EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Za-z0-9][\w.+-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
PHONE_RE = re.compile(r"(?<![\w/])\+?\(?\d[\d\s().-]{8,16}\d(?!\w)")
URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s|<>()\"']+|(?:linkedin\.com|github\.com|gitlab\.com)/[^\s|<>()\"',]+", re.I
)


def is_phone(raw: str) -> bool:
    if re.search(r"(?:19|20)\d{2}\s*[-–.\s]\s*(?:19|20)\d{2}", raw):  # a date range
        return False
    return 10 <= len(re.sub(r"\D", "", raw)) <= 15


def redact_contacts(text: str) -> str:
    """Strip direct contact details before text goes to the model, which does not need them."""
    text = EMAIL_RE.sub("[email]", text)
    text = URL_RE.sub("[link]", text)
    return PHONE_RE.sub(lambda m: "[phone]" if is_phone(m[0]) else m[0], text)
