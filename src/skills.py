"""Skill vocabulary, alias normalisation, related skills, role title families and evidence levels.

This is a taxonomy, not data about any employer or listing.
"""
from __future__ import annotations

import re

# canonical display name -> aliases (lowercase)
SKILLS: dict[str, list[str]] = {
    "Python": ["python", "py"], "Java": ["java"], "JavaScript": ["javascript", "js", "es6", "ecmascript"],
    "TypeScript": ["typescript", "ts"], "C": ["c"], "C++": ["c++", "cpp"], "C#": ["c#", "csharp"],
    ".NET": [".net", "dotnet", "asp.net"], "Go": ["golang"], "Rust": ["rust"], "Kotlin": ["kotlin"],
    "Swift": ["swift"], "Dart": ["dart"], "R": ["r"], "Scala": ["scala"], "PHP": ["php"], "Ruby": ["ruby"],
    "SQL": ["sql", "mysql", "postgresql", "postgres", "sqlite", "pl/sql", "t-sql"],
    "NoSQL": ["nosql", "mongodb", "mongo", "dynamodb", "cassandra", "redis"],
    "HTML": ["html", "html5"], "CSS": ["css", "css3", "tailwind", "tailwindcss", "sass", "scss"],
    "React": ["react", "react.js", "reactjs"], "React Native": ["react native"], "Angular": ["angular", "angularjs"],
    "Vue": ["vue", "vue.js", "vuejs"], "Next.js": ["next.js", "nextjs"],
    "Node.js": ["node.js", "nodejs", "node"], "Express": ["express", "express.js", "expressjs"],
    "Django": ["django"], "Flask": ["flask"], "FastAPI": ["fastapi"], "Spring": ["spring", "spring boot", "springboot"],
    "Ruby on Rails": ["rails", "ruby on rails"], "Flutter": ["flutter"], "Android": ["android"], "iOS": ["ios"],
    "Git": ["git", "github", "gitlab", "version control"], "Linux": ["linux", "unix", "bash", "shell scripting"],
    "Docker": ["docker", "containers"], "Kubernetes": ["kubernetes", "k8s"],
    "AWS": ["aws", "amazon web services", "ec2", "s3", "lambda"], "GCP": ["gcp", "google cloud", "google cloud platform"],
    "Azure": ["azure", "microsoft azure"], "Firebase": ["firebase", "firestore"],
    "REST APIs": ["rest api", "rest apis", "restful", "restful apis", "api development"], "GraphQL": ["graphql"],
    "Microservices": ["microservices", "micro-services"], "System Design": ["system design", "distributed systems"],
    "Data Structures & Algorithms": ["data structures", "algorithms", "dsa", "data structures and algorithms"],
    "OOP": ["oop", "object oriented programming", "object-oriented programming", "object-oriented"],
    "Machine Learning": ["machine learning", "ml"], "Deep Learning": ["deep learning", "dl", "neural networks"],
    "NLP": ["nlp", "natural language processing"], "Computer Vision": ["computer vision", "cv", "opencv", "image processing"],
    "LLMs": ["llm", "llms", "large language models", "genai", "generative ai", "gen ai", "prompt engineering", "rag"],
    "PyTorch": ["pytorch", "torch"], "TensorFlow": ["tensorflow", "keras"], "scikit-learn": ["scikit-learn", "sklearn"],
    "Pandas": ["pandas"], "NumPy": ["numpy"], "Statistics": ["statistics", "statistical analysis", "probability"],
    "Data Analysis": ["data analysis", "data analytics", "analytics"], "Data Visualization": ["data visualization", "matplotlib", "seaborn", "plotly"],
    "Excel": ["excel", "ms excel", "spreadsheets"], "Power BI": ["power bi", "powerbi"], "Tableau": ["tableau"],
    "Spark": ["spark", "pyspark", "apache spark"], "ETL": ["etl", "data pipelines", "data engineering", "airflow"],
    "Figma": ["figma"], "UI/UX": ["ui/ux", "ux", "ui", "user experience", "user interface design", "wireframing"],
    "Embedded Systems": ["embedded", "embedded systems", "microcontrollers", "arduino", "raspberry pi", "stm32"],
    "MATLAB": ["matlab", "simulink"], "ROS": ["ros", "ros2", "robot operating system"],
    "Verilog": ["verilog", "vhdl", "systemverilog", "fpga"], "Cybersecurity": ["cybersecurity", "cyber security", "network security", "penetration testing"],
    "Networking": ["networking", "tcp/ip", "computer networks"], "CI/CD": ["ci/cd", "jenkins", "github actions", "devops"],
    "Testing": ["unit testing", "pytest", "selenium", "jest", "junit", "test automation", "qa"],
    "Blockchain": ["blockchain", "solidity", "web3"], "CAD": ["cad", "autocad", "solidworks", "catia", "fusion 360"],
    # soft skills
    "Communication": ["communication", "communication skills"], "Teamwork": ["teamwork", "collaboration", "team player"],
    "Problem Solving": ["problem solving", "problem-solving", "analytical thinking"], "Leadership": ["leadership"],
}
SOFT_SKILLS = {"Communication", "Teamwork", "Problem Solving", "Leadership"}

# Semantic neighbours used when embeddings are unavailable: having the key implies the values.
RELATED: dict[str, set[str]] = {
    "PyTorch": {"Deep Learning", "Machine Learning", "Python"}, "TensorFlow": {"Deep Learning", "Machine Learning", "Python"},
    "Deep Learning": {"Machine Learning"}, "NLP": {"Machine Learning"}, "Computer Vision": {"Machine Learning"},
    "LLMs": {"NLP", "Machine Learning"}, "scikit-learn": {"Machine Learning", "Python"}, "Pandas": {"Data Analysis", "Python"},
    "NumPy": {"Python"}, "React": {"JavaScript", "HTML", "CSS"}, "Next.js": {"React", "JavaScript"},
    "React Native": {"React", "JavaScript"}, "Angular": {"TypeScript", "JavaScript"}, "Vue": {"JavaScript"},
    "TypeScript": {"JavaScript"}, "Node.js": {"JavaScript", "REST APIs"}, "Express": {"Node.js", "REST APIs"},
    "Django": {"Python", "REST APIs"}, "Flask": {"Python", "REST APIs"}, "FastAPI": {"Python", "REST APIs"},
    "Spring": {"Java", "REST APIs"}, "Flutter": {"Dart"}, "Kubernetes": {"Docker"}, "Spark": {"Python", "SQL"},
    "Power BI": {"Data Visualization", "Data Analysis"}, "Tableau": {"Data Visualization", "Data Analysis"},
    "Excel": {"Data Analysis"}, "Firebase": {"NoSQL"}, "Microservices": {"REST APIs"},
}

_ALIAS = {a: c for c, al in SKILLS.items() for a in al + [c.lower()]}


def canonical_skill(name: str) -> str:
    """'react.js' -> 'React', 'ML' -> 'Machine Learning'. Unknown names are title-cased as given."""
    s = " ".join(str(name).split())
    return _ALIAS.get(s.lower(), s if not s.islower() else s.title())


def _pattern(alias: str) -> re.Pattern:
    if len(alias) == 1:  # C, R: case-sensitive standalone letters
        return re.compile(rf"(?<![\w+#.'/-]){re.escape(alias.upper())}(?![\w+#'/-])")
    if len(alias) == 2 and alias.isalpha():  # ML, CV, JS, UI: must be upper case in text
        return re.compile(rf"(?<![\w]){re.escape(alias.upper())}(?![\w])")
    return re.compile(rf"(?<![\w]){re.escape(alias)}(?![\w+#])", re.I)


_PATTERNS = {c: [_pattern(a) for a in set(al + [c.lower()]) if a not in ("py",)] for c, al in SKILLS.items()}


def skills_in_text(text: str, include_soft: bool = False) -> set[str]:
    found = {c for c, pats in _PATTERNS.items() if any(p.search(text or "") for p in pats)}
    return found if include_soft else found - SOFT_SKILLS


def skill_in_text(skill: str, text: str) -> bool:
    c = canonical_skill(skill)
    pats = _PATTERNS.get(c) or [_pattern(skill.lower())]
    return any(p.search(text or "") for p in pats)


# ---- evidence levels (Jobright / Teal style) --------------------------------

PROJECT_RE = re.compile(r"\b(project|built|developed|implemented|created|designed|hackathon|capstone|github)\b", re.I)
WORK_RE = re.compile(r"\b(intern(ed|ship)?|worked|work experience|employment|at [A-Z][\w&.]+ (as|for)|"
                     r"software engineer at|developer at|experience)\b", re.I)


def skill_levels(skills: list[str], text: str) -> dict[str, int]:
    """1 = mentioned only, 2 = used in a project, 3 = used in work experience (line-level evidence)."""
    lines = [l for l in re.split(r"[\n.;•]", text or "") if l.strip()]
    out: dict[str, int] = {}
    for s in skills:
        level = 1
        for line in lines:
            if not skill_in_text(s, line):
                continue
            if WORK_RE.search(line):
                level = 3
                break
            if PROJECT_RE.search(line):
                level = max(level, 2)
        out[canonical_skill(s)] = level
    return out


# ---- role title families -----------------------------------------------------

TITLE_FAMILIES: dict[str, list[str]] = {
    "software": ["software engineering intern", "software engineer intern", "SWE intern", "SDE intern",
                 "software developer intern", "developer trainee", "backend intern", "frontend intern",
                 "full stack intern", "graduate engineer trainee software"],
    "data": ["data analyst intern", "data science intern", "data scientist intern", "business analyst intern",
             "analytics intern", "data engineering intern", "BI intern"],
    "ml": ["machine learning intern", "ML engineer intern", "AI intern", "AI/ML intern", "deep learning intern",
           "applied scientist intern", "research intern machine learning", "computer vision intern", "NLP intern"],
    "web": ["web developer intern", "frontend developer intern", "react developer intern", "full stack developer intern"],
    "mobile": ["mobile developer intern", "android developer intern", "iOS developer intern", "flutter developer intern"],
    "devops": ["devops intern", "cloud intern", "site reliability intern", "platform engineering intern"],
    "security": ["cybersecurity intern", "security analyst intern", "information security intern"],
    "design": ["UI/UX design intern", "product design intern", "UX research intern"],
    "product": ["product management intern", "associate product manager intern", "product analyst intern"],
    "hardware": ["embedded systems intern", "hardware engineering intern", "VLSI intern", "electronics intern", "robotics intern"],
    "core": ["mechanical engineering intern", "design engineer trainee", "graduate engineer trainee", "manufacturing intern"],
    "finance": ["summer analyst", "finance intern", "investment banking summer analyst", "quant intern"],
}
_FAMILY_KEYS = [
    ("ml", r"\b(ml|machine learning|ai|artificial intelligence|deep learning|nlp|computer vision|applied scien)"),
    ("data", r"\b(data|analyst|analytics|business intelligence|bi)\b"),
    ("mobile", r"\b(android|ios|mobile|flutter)\b"),
    ("web", r"\b(web|frontend|front[- ]end|react)\b"),
    ("devops", r"\b(devops|cloud|sre|site reliability|platform)\b"),
    ("security", r"\b(security|cyber)\b"),
    ("design", r"\b(design|ui|ux)\b(?!.*engineer)"),
    ("product", r"\b(product|apm)\b"),
    ("hardware", r"\b(embedded|hardware|vlsi|electronics|robotics|firmware)\b"),
    ("finance", r"\b(finance|quant|investment|summer analyst)\b"),
    ("core", r"\b(mechanical|civil|manufacturing|production)\b"),
    ("software", r"\b(software|swe|sde|developer|backend|back[- ]end|full[- ]?stack|programmer|engineer)\b"),
]


def role_family(role: str) -> str | None:
    for fam, rx in _FAMILY_KEYS:
        if re.search(rx, role, re.I):
            return fam
    return None


def expand_roles(roles: list[str]) -> list[str]:
    """'SDE intern' -> the software family. Keeps the user's own wording first."""
    out: list[str] = []
    for r in roles:
        out.append(r)
        fam = role_family(r)
        if fam:
            out += TITLE_FAMILIES[fam]
    seen, uniq = set(), []
    for t in out:
        if t.lower() not in seen:
            seen.add(t.lower())
            uniq.append(t)
    return uniq
