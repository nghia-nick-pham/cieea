"""Keyword taxonomy of technologies: detect them in text and map package names to them.

Every canonical name matches its own lowercase form plus its aliases, case-insensitively.
Names that are also common English words ("Go", "Rust", "REST", ...) are listed in
EXACT_CASE instead and only match with that exact capitalisation.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

TAXONOMY: dict[str, list[str]] = {
    # ---- languages
    "Python": ["python3"],
    "Java": [],
    "JavaScript": ["js", "ecmascript"],
    "TypeScript": [],
    "Go": ["golang"],
    "Rust": ["rustlang"],
    "C++": ["cpp"],
    "C#": ["csharp"],
    "Ruby": [],
    "PHP": [],
    "Kotlin": [],
    "Swift": [],
    "Scala": [],
    "Elixir": [],
    "Erlang": [],
    "Haskell": [],
    "Clojure": [],
    "Perl": [],
    "Lua": [],
    "Dart": [],
    "Objective-C": ["objc"],
    "Bash": ["shell scripting", "shell script"],
    "SQL": [],
    "MATLAB": [],
    "Groovy": [],
    "F#": ["fsharp"],
    "Solidity": [],
    "HTML": ["html5"],
    "CSS": ["css3"],
    "Sass": ["scss"],
    # ---- frontend
    "React": ["react.js", "reactjs"],
    "React Native": [],
    "Next.js": ["nextjs"],
    "Vue.js": ["vue", "vuejs"],
    "Nuxt": ["nuxt.js", "nuxtjs"],
    "Angular": ["angularjs"],
    "Svelte": ["sveltekit"],
    "jQuery": [],
    "Redux": [],
    "Tailwind CSS": ["tailwind", "tailwindcss"],
    "Bootstrap": [],
    "Webpack": [],
    "Vite": [],
    "Storybook": [],
    "Gatsby": [],
    "Remix": [],
    "Ember.js": ["emberjs"],
    # ---- backend
    "Node.js": ["nodejs", "node"],
    "Express": ["express.js", "expressjs"],
    "NestJS": ["nest.js"],
    "Django": [],
    "Flask": [],
    "FastAPI": [],
    "Spring": [],
    "Spring Boot": [],
    "Ruby on Rails": ["ror"],
    "Laravel": [],
    "Symfony": [],
    "ASP.NET": ["asp.net core"],
    ".NET": ["dotnet", ".net core"],
    "Phoenix": [],
    "Ktor": [],
    "Quarkus": [],
    "Micronaut": [],
    "GraphQL": [],
    "gRPC": [],
    "REST": ["rest api", "rest apis", "restful"],
    "Celery": [],
    "SQLAlchemy": [],
    "Hibernate": [],
    "Pydantic": [],
    # ---- databases and storage
    "PostgreSQL": ["postgres", "psql"],
    "MySQL": [],
    "MariaDB": [],
    "SQLite": [],
    "Microsoft SQL Server": ["sql server", "mssql"],
    "Oracle Database": ["oracle db"],
    "MongoDB": ["mongo"],
    "Redis": [],
    "Cassandra": [],
    "DynamoDB": [],
    "Elasticsearch": ["elastic search"],
    "OpenSearch": [],
    "Neo4j": [],
    "CockroachDB": [],
    "ClickHouse": [],
    "Snowflake": [],
    "BigQuery": [],
    "Redshift": [],
    "Firestore": [],
    "Supabase": [],
    "Memcached": [],
    "InfluxDB": [],
    "TimescaleDB": [],
    # ---- messaging
    "Kafka": ["apache kafka"],
    "RabbitMQ": [],
    "Amazon SQS": ["sqs"],
    "NATS": [],
    "Apache Pulsar": ["pulsar"],
    "Google Pub/Sub": ["pub/sub", "pubsub"],
    # ---- cloud
    "AWS": ["amazon web services"],
    "GCP": ["google cloud", "google cloud platform"],
    "Azure": ["microsoft azure"],
    "AWS Lambda": [],
    "Amazon S3": ["s3"],
    "Amazon EC2": ["ec2"],
    "Amazon ECS": ["ecs"],
    "Amazon EKS": ["eks"],
    "Cloudflare": [],
    "Heroku": [],
    "Vercel": [],
    "Netlify": [],
    "Fly.io": [],
    "DigitalOcean": ["digital ocean"],
    "Firebase": [],
    # ---- infrastructure and observability
    "Docker": ["dockerfile", "docker compose", "docker-compose"],
    "Kubernetes": ["k8s"],
    "Helm": [],
    "Terraform": [],
    "Pulumi": [],
    "Ansible": [],
    "Nginx": [],
    "Linux": [],
    "Prometheus": [],
    "Grafana": [],
    "Datadog": [],
    "Sentry": [],
    "New Relic": [],
    "OpenTelemetry": ["otel"],
    "Istio": [],
    "Envoy": [],
    "Argo CD": ["argocd"],
    "HashiCorp Vault": [],
    "CloudFormation": [],
    "AWS CDK": [],
    "Microservices": ["microservice"],
    "Kibana": [],
    "Splunk": [],
    "PagerDuty": [],
    # ---- CI/CD and tooling
    "Git": [],
    "GitHub Actions": [],
    "GitLab CI": ["gitlab-ci", "gitlab ci/cd"],
    "Jenkins": [],
    "CircleCI": [],
    "Travis CI": [],
    "Azure Pipelines": [],
    "Buildkite": [],
    "CI/CD": ["continuous integration", "continuous delivery", "continuous deployment"],
    # ---- testing
    "pytest": [],
    "unittest": [],
    "Jest": [],
    "Vitest": [],
    "Mocha": [],
    "JUnit": [],
    "TestNG": [],
    "RSpec": [],
    "Cypress": [],
    "Playwright": [],
    "Selenium": [],
    "Puppeteer": [],
    "Testing Library": ["react testing library"],
    # ---- data and ML
    "pandas": [],
    "NumPy": [],
    "SciPy": [],
    "scikit-learn": ["sklearn"],
    "TensorFlow": [],
    "PyTorch": ["torch"],
    "Keras": [],
    "JAX": [],
    "Hugging Face": ["huggingface"],
    "Apache Spark": ["pyspark"],
    "Apache Airflow": ["airflow"],
    "dbt": [],
    "Hadoop": [],
    "Apache Flink": ["flink"],
    "Databricks": [],
    "MLflow": [],
    "Jupyter": [],
    "LangChain": [],
    "LLM": ["llms", "large language model", "large language models"],
    "Kubeflow": [],
    "Dask": [],
    "Polars": [],
    "Tableau": [],
    "Power BI": [],
    "Looker": [],
    "ETL": [],
    # ---- mobile
    "Android": [],
    "iOS": [],
    "Flutter": [],
    "SwiftUI": [],
    "Jetpack Compose": [],
    "Xamarin": [],
    # ---- protocols and standards
    "OAuth": ["oauth2", "oauth 2.0"],
    "JWT": [],
    "WebSockets": ["websocket"],
    "Protobuf": ["protocol buffers"],
    "OpenAPI": ["swagger"],
}

# Spellings that are also English words: match only with this exact capitalisation.
# When the canonical name is itself listed, its lowercase form is NOT an alias.
EXACT_CASE: dict[str, list[str]] = {
    "Go": ["Go"],
    "Rust": ["Rust"],
    "Swift": ["Swift"],
    "Dart": ["Dart"],
    "Spring": ["Spring"],
    "Express": ["Express"],
    "Flask": ["Flask"],
    "Phoenix": ["Phoenix"],
    "Remix": ["Remix"],
    "Bootstrap": ["Bootstrap"],
    "Helm": ["Helm"],
    "Envoy": ["Envoy"],
    "REST": ["REST"],
    "NATS": ["NATS"],
    "JAX": ["JAX"],
    "Ruby on Rails": ["Rails"],
    "Apache Spark": ["Spark"],
}

# Package name (lowercase; npm scope, Maven group or Composer vendor also work) -> tech.
PACKAGE_MAP: dict[str, str] = {
    # python
    "django": "Django", "djangorestframework": "Django", "flask": "Flask",
    "fastapi": "FastAPI", "sqlalchemy": "SQLAlchemy", "celery": "Celery",
    "pydantic": "Pydantic", "pytest": "pytest", "pandas": "pandas", "numpy": "NumPy",
    "scipy": "SciPy", "scikit-learn": "scikit-learn", "sklearn": "scikit-learn",
    "tensorflow": "TensorFlow", "torch": "PyTorch", "keras": "Keras", "jax": "JAX",
    "transformers": "Hugging Face", "pyspark": "Apache Spark",
    "apache-airflow": "Apache Airflow", "boto3": "AWS", "botocore": "AWS",
    "psycopg": "PostgreSQL", "psycopg2": "PostgreSQL", "psycopg2-binary": "PostgreSQL",
    "asyncpg": "PostgreSQL", "pymongo": "MongoDB", "motor": "MongoDB", "redis": "Redis",
    "kafka-python": "Kafka", "confluent-kafka": "Kafka", "elasticsearch": "Elasticsearch",
    "mlflow": "MLflow", "langchain": "LangChain", "dbt-core": "dbt", "polars": "Polars",
    "dask": "Dask", "selenium": "Selenium", "playwright": "Playwright", "grpcio": "gRPC",
    "graphene": "GraphQL", "pymysql": "MySQL", "mysqlclient": "MySQL",
    "opentelemetry-api": "OpenTelemetry", "opentelemetry-sdk": "OpenTelemetry",
    "sentry-sdk": "Sentry", "prometheus-client": "Prometheus", "jupyter": "Jupyter",
    "google-cloud-storage": "GCP", "azure-storage-blob": "Azure",
    # javascript / typescript
    "react": "React", "react-dom": "React", "react-native": "React Native",
    "next": "Next.js", "vue": "Vue.js", "nuxt": "Nuxt", "@angular": "Angular",
    "svelte": "Svelte", "@sveltejs": "Svelte", "jquery": "jQuery", "redux": "Redux",
    "@reduxjs": "Redux", "tailwindcss": "Tailwind CSS", "bootstrap": "Bootstrap",
    "webpack": "Webpack", "vite": "Vite", "storybook": "Storybook", "@storybook": "Storybook",
    "gatsby": "Gatsby", "@remix-run": "Remix", "express": "Express", "@nestjs": "NestJS",
    "typescript": "TypeScript", "jest": "Jest", "vitest": "Vitest", "mocha": "Mocha",
    "cypress": "Cypress", "@playwright": "Playwright", "puppeteer": "Puppeteer",
    "@testing-library": "Testing Library", "graphql": "GraphQL", "@apollo": "GraphQL",
    "pg": "PostgreSQL", "mysql": "MySQL", "mysql2": "MySQL", "mongoose": "MongoDB",
    "mongodb": "MongoDB", "ioredis": "Redis", "kafkajs": "Kafka", "aws-sdk": "AWS",
    "@aws-sdk": "AWS", "aws-cdk-lib": "AWS CDK", "@google-cloud": "GCP", "@azure": "Azure",
    "firebase": "Firebase", "@supabase": "Supabase", "socket.io": "WebSockets",
    "ws": "WebSockets", "jsonwebtoken": "JWT", "@sentry": "Sentry",
    "@opentelemetry": "OpenTelemetry", "sass": "Sass", "@grpc": "gRPC",
    # jvm (Maven group ids / artifacts)
    "junit": "JUnit", "org.junit": "JUnit", "org.junit.jupiter": "JUnit",
    "org.testng": "TestNG", "testng": "TestNG", "org.springframework": "Spring",
    "org.springframework.boot": "Spring Boot", "org.hibernate": "Hibernate",
    "io.ktor": "Ktor", "io.quarkus": "Quarkus", "io.micronaut": "Micronaut",
    "org.apache.kafka": "Kafka", "org.postgresql": "PostgreSQL",
    # ruby / php
    "rails": "Ruby on Rails", "rspec": "RSpec", "rspec-rails": "RSpec",
    "laravel": "Laravel", "symfony": "Symfony", "phoenix": "Phoenix",
}

_BEFORE = r"(?<![\w.+#@])"
_AFTER = r"(?![\w+#]|\.\w)"


def _loose_canonical(canonical: str) -> bool:
    """True if the canonical name itself matches case-insensitively."""
    return canonical not in EXACT_CASE.get(canonical, [])


def _lookup_table() -> dict[str, str]:
    table: dict[str, str] = {}
    for canonical, aliases in TAXONOMY.items():
        if _loose_canonical(canonical):
            table[canonical.lower()] = canonical
        for alias in aliases:
            table[alias.lower()] = canonical
    for canonical, spellings in EXACT_CASE.items():
        for spelling in spellings:
            table.setdefault(spelling.lower(), canonical)
    return table


def _alternation(terms: Iterable[str]) -> str:
    return "|".join(re.escape(t) for t in sorted(set(terms), key=len, reverse=True))


def _compile() -> list[tuple[str, re.Pattern[str]]]:
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for canonical, aliases in TAXONOMY.items():
        loose = [a.lower() for a in aliases]
        if _loose_canonical(canonical):
            loose.append(canonical.lower())
        if loose:
            patterns.append((canonical, re.compile(
                f"{_BEFORE}(?:{_alternation(loose)}){_AFTER}", re.IGNORECASE)))
        if canonical in EXACT_CASE:
            patterns.append((canonical, re.compile(
                f"{_BEFORE}(?:{_alternation(EXACT_CASE[canonical])}){_AFTER}")))
    return patterns


_LOOKUP = _lookup_table()
_PATTERNS = _compile()
_VERSION_SPLIT = re.compile(r"[\s<>=!~;\[(,^@]")


def normalize(term: str) -> str:
    """Map an alias or canonical name (any case) to its canonical name; else return it stripped."""
    stripped = term.strip()
    return _LOOKUP.get(stripped.lower(), stripped)


def detect(text: str) -> set[str]:
    """Return canonical technologies mentioned in ``text`` (word-boundary matches)."""
    if not text:
        return set()
    return {canonical for canonical, pattern in _PATTERNS if pattern.search(text)}


def _package_candidates(name: str) -> list[str]:
    n = name.strip().lower()
    if n.startswith("@"):  # npm scope: @nestjs/core or @nestjs/core@10.0.0
        n = re.sub(r"(?<=.)@[^/]*$", "", n)
        return [n, n.split("/")[0]]
    base = _VERSION_SPLIT.split(n, maxsplit=1)[0]
    out = [base]
    if ":" in base:  # maven group:artifact
        out += base.split(":")
    if "/" in base:  # composer vendor/package, go module paths
        out.append(base.split("/")[0])
    for part in list(out):
        segs = part.split(".")
        out += [".".join(segs[:i]) for i in range(len(segs) - 1, 1, -1)]
    if "-" in base:
        out.append(base.split("-")[0])
    return out


def from_packages(names: Iterable[str]) -> set[str]:
    """Map dependency/package names (versions allowed) to canonical technologies."""
    techs: set[str] = set()
    for name in names:
        for candidate in _package_candidates(name):
            tech = PACKAGE_MAP.get(candidate) or _LOOKUP.get(candidate)
            if tech:
                techs.add(tech)
                break
    return techs
