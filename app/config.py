"""Конфігурація з .env / змінних середовища."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    verify_token: str
    app_id: str
    app_secret: str
    page_access_token: str
    graph_version: str
    human_agent_tag: bool
    admin_username: str
    admin_password: str
    session_secret: str
    cookie_secure: bool
    dry_run: bool
    skip_signature_check: bool
    db_path: str
    business_name: str
    contact_email: str
    site_url: str
    site_agent_api_key: str
    openai_api_key: str
    openai_model: str
    openai_embed_model: str
    mono_token: str
    nova_api_key: str
    nova_sender_ref: str
    nova_city_sender_ref: str
    nova_sender_warehouse_ref: str
    nova_contact_sender_ref: str
    nova_sender_phone: str
    nova_description: str
    nova_cargo_type: str
    lp_crm_api_url: str
    lp_crm_api_key: str
    lp_crm_outgoing_api_key: str
    lp_crm_country: str
    lp_crm_office: str
    lp_crm_default_product_id: str
    lp_crm_site_host: str
    catalog_source: str
    catalog_sync_hours: int

    def validate(self) -> None:
        """Базова перевірка .env. Токен сторінки можна задати пізніше в адмінці."""
        problems = []
        if not self.verify_token:
            problems.append("VERIFY_TOKEN порожній")
        if not self.admin_username:
            problems.append("ADMIN_USERNAME порожній")
        if not self.admin_password:
            problems.append("ADMIN_PASSWORD порожній")
        if len(self.session_secret) < 16:
            problems.append("SESSION_SECRET порожній або надто короткий")
        if problems:
            raise RuntimeError("Помилка конфігурації (.env): " + "; ".join(problems))


def load() -> Config:
    db_path = os.getenv("DB_PATH", "data/inbox.db")
    if not os.path.isabs(db_path):
        db_path = str(BASE_DIR / db_path)
    return Config(
        verify_token=os.getenv("VERIFY_TOKEN", "").strip(),
        app_id=os.getenv("APP_ID", "").strip(),
        app_secret=os.getenv("APP_SECRET", "").strip(),
        page_access_token=os.getenv("PAGE_ACCESS_TOKEN", "").strip(),
        graph_version=os.getenv("GRAPH_VERSION", "v27.0").strip(),
        human_agent_tag=_flag("HUMAN_AGENT_TAG"),
        admin_username=os.getenv("ADMIN_USERNAME", "").strip(),
        admin_password=os.getenv("ADMIN_PASSWORD", ""),
        session_secret=os.getenv("SESSION_SECRET", "").strip(),
        cookie_secure=_flag("COOKIE_SECURE"),
        dry_run=_flag("DRY_RUN"),
        skip_signature_check=_flag("SKIP_SIGNATURE_CHECK"),
        db_path=db_path,
        business_name=os.getenv("BUSINESS_NAME", "13pm tactic"),
        contact_email=os.getenv("CONTACT_EMAIL", ""),
        site_url=os.getenv("SITE_URL", os.getenv("PUBLIC_URL", "https://13pm.com.ua")).rstrip("/"),
        site_agent_api_key=os.getenv("SITE_AGENT_API_KEY", "").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini").strip() or "gpt-4.1-mini",
        openai_embed_model=os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small").strip() or "text-embedding-3-small",
        mono_token=os.getenv("MONO_TOKEN", os.getenv("NEXT_PUBLIC_MONO_TOKEN", "")).strip(),
        nova_api_key=os.getenv("NOVA_POSHTA_API_KEY", "").strip(),
        nova_sender_ref=os.getenv("NOVA_POSHTA_SENDER_REF", "").strip(),
        nova_city_sender_ref=os.getenv("NOVA_POSHTA_CITY_SENDER_REF", "").strip(),
        nova_sender_warehouse_ref=os.getenv("NOVA_POSHTA_SENDER_WAREHOUSE_REF", "").strip(),
        nova_contact_sender_ref=os.getenv("NOVA_POSHTA_CONTACT_SENDER_REF", "").strip(),
        nova_sender_phone=os.getenv("NOVA_POSHTA_SENDERS_PHONE", "").strip(),
        nova_description=os.getenv("NOVA_POSHTA_DESCRIPTION", "Одяг").strip() or "Одяг",
        nova_cargo_type=os.getenv("NOVA_POSHTA_CARGO_TYPE", "Parcel").strip() or "Parcel",
        lp_crm_api_url=os.getenv("LP_CRM_API_URL", "").strip(),
        lp_crm_api_key=os.getenv("LP_CRM_API_KEY", "").strip(),
        lp_crm_outgoing_api_key=os.getenv("LP_CRM_OUTGOING_API_KEY", "").strip(),
        lp_crm_country=os.getenv("LP_CRM_COUNTRY", "UA").strip() or "UA",
        lp_crm_office=os.getenv("LP_CRM_OFFICE", "1").strip() or "1",
        lp_crm_default_product_id=os.getenv("LP_CRM_DEFAULT_PRODUCT_ID", "1").strip() or "1",
        lp_crm_site_host=os.getenv("LP_CRM_SITE_HOST", "13pm.com.ua").strip(),
        catalog_source=(os.getenv("CATALOG_SOURCE", "crm") or "crm").strip().lower(),
        catalog_sync_hours=max(1, min(168, int(os.getenv("CATALOG_SYNC_HOURS", "4") or "4"))),
    )


cfg = load()
