"""
DHIS2 Partner Importer - Standalone Web Application Backend

This module implements the FastAPI backend for the standalone web application.
It exposes REST endpoints for:
1. Fetching partner configurations and running health checks on connections.
2. Managing the ETL pipeline (extracting, transforming/validating, running dry run, and importing).
3. Downloading and uploading Excel mapping configurations.
4. Managing application settings (.env credentials and dynamic yaml config) dynamically.

Run locally using:
    uvicorn src.app:app --port 8005 --reload
"""

import os
import sys
import logging
import shutil
import yaml
import io
import uuid
from datetime import datetime
import pandas as pd
from typing import Optional, Dict, Any
from urllib.parse import urlparse
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, BackgroundTasks, Depends, Cookie, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.config.config_loader import ConfigLoader
from src.dhis2.client import DHIS2Client, DHIS2Error
from src.dhis2.analytics import extract_partner_data
from src.transformation.transformer import transform_partner_data
from src.validation.validator import validate_transformed_data
from src.dhis2.importer import import_to_dhis2

# Initialize logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize FastAPI App
app = FastAPI(
    title="DISC DHIS2 Data Importer Backend",
    description="Backend API for managing DHIS2 integration, credentials, and data pipeline.",
    version="2.0.0"
)

# Initialize SQLite database on app startup
from src.utils.db import (
    init_db, get_session_user, create_session, delete_session,
    verify_password, get_user, create_user, delete_user,
    list_users, get_audit_logs, log_action, update_user_password
)
init_db()

# --- AUTHENTICATION DEPENDENCIES & MODELS ---

def get_current_user(session_id: Optional[str] = Cookie(None)):
    if not session_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = get_session_user(session_id)
    if not user:
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    return user

def get_admin_user(current_user: Dict[str, Any] = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin permissions required")
    return current_user

class LoginRequest(BaseModel):
    username: str
    password: str

class UserCreateRequest(BaseModel):
    username: str
    password: str
    role: str

class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str

# Global variables for caching active dataframes and configs
# Key: partner_id, Value: dict containing 'raw_df', 'transformed_df', 'validation_report'
active_state: Dict[str, Dict[str, Any]] = {}

def get_config_loader() -> ConfigLoader:
    """Instantiates and returns the ConfigLoader pointing to the config directory."""
    config_dir = os.path.join(PROJECT_ROOT, "config")
    # Reload environment variables before loading configs to ensure changes are reflected
    load_dotenv(os.path.join(PROJECT_ROOT, ".env"), override=True)
    return ConfigLoader(config_dir=config_dir)

# --- REQUEST AND RESPONSE MODELS ---

class ExtractRequest(BaseModel):
    partner_id: str
    report_id: str
    year: str
    month: str
    source_id: Optional[str] = None

class ValidateRequest(BaseModel):
    partner_id: str

class DryRunRequest(BaseModel):
    partner_id: str
    ignore_missing_mappings: bool = False

class ImportRequest(BaseModel):
    partner_id: str
    ignore_missing_mappings: bool = False
    mark_as_complete: bool = False

class SettingsUpdate(BaseModel):
    destination_url: str
    destination_username: str
    destination_password: str
    destination_pat: Optional[str] = ""
    verify_ssl: bool = True
    partners: Dict[str, Dict[str, Any]]  # Key: partner ID, Value: partner data (name, attribute_option_combo)
    reports: Dict[str, Dict[str, Any]]   # Key: report ID, Value: report data (name, pivot_table_url, data_set)
    sources: Dict[str, Dict[str, Any]]   # Key: base_url, Value: source data (base_url, username, password)

# --- AUTHENTICATION & ACCESS CONTROL ENDPOINTS ---

@app.post("/api/login")
def login(request: Request, response: Response, payload: LoginRequest):
    username = payload.username.strip()
    password = payload.password
    
    user = get_user(username)
    if not user or not verify_password(password, user["password_hash"]):
        log_action(username or "unknown", "Failed Login", "Invalid credentials", request.client.host)
        raise HTTPException(status_code=400, detail="Invalid username or password")
        
    session_id = create_session(username)
    response.set_cookie(
        key="session_id",
        value=session_id,
        httponly=True,
        max_age=86400,
        samesite="lax",
        secure=False
    )
    log_action(username, "Login", "User logged in successfully", request.client.host)
    return {"status": "success", "username": username, "role": user["role"]}

@app.post("/api/logout")
def logout(request: Request, response: Response, session_id: Optional[str] = Cookie(None)):
    if session_id:
        user = get_session_user(session_id)
        username = user["username"] if user else "unknown"
        delete_session(session_id)
        log_action(username, "Logout", "User logged out", request.client.host)
        
    response.delete_cookie(key="session_id")
    return {"status": "success", "message": "Logged out successfully"}

@app.get("/api/me")
def get_me(current_user: Dict[str, Any] = Depends(get_current_user)):
    return {"status": "success", "username": current_user["username"], "role": current_user["role"]}

@app.get("/api/users")
def get_users_list(current_user: Dict[str, Any] = Depends(get_admin_user)):
    users = list_users()
    return {"status": "success", "users": users}

@app.post("/api/users")
def add_new_user(request: Request, payload: UserCreateRequest, current_user: Dict[str, Any] = Depends(get_admin_user)):
    username = payload.username.strip()
    password = payload.password
    role = payload.role.strip().lower()
    
    if not username or not password or role not in ("admin", "operator"):
        raise HTTPException(status_code=400, detail="Invalid username, password, or role")
        
    success = create_user(username, password, role)
    if not success:
        raise HTTPException(status_code=400, detail=f"User '{username}' already exists")
        
    log_action(current_user["username"], "Create User", f"Created user: {username} ({role})", request.client.host)
    return {"status": "success", "message": f"User '{username}' registered successfully."}

@app.delete("/api/users/{target_username}")
def remove_user(request: Request, target_username: str, current_user: Dict[str, Any] = Depends(get_admin_user)):
    target_username = target_username.strip()
    if target_username == current_user["username"]:
        raise HTTPException(status_code=400, detail="You cannot delete yourself.")
        
    users = list_users()
    admins = [u for u in users if u["role"] == "admin"]
    target_user = get_user(target_username)
    if target_user and target_user["role"] == "admin" and len(admins) <= 1:
        raise HTTPException(status_code=400, detail="Cannot delete the last administrator.")
        
    success = delete_user(target_username)
    if not success:
        raise HTTPException(status_code=404, detail=f"User '{target_username}' not found.")
        
    log_action(current_user["username"], "Delete User", f"Deleted user: {target_username}", request.client.host)
    return {"status": "success", "message": f"User '{target_username}' deleted successfully."}

@app.post("/api/users/change-password")
def change_password(request: Request, payload: PasswordChangeRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Allows logged-in users to update their own passwords."""
    username = current_user["username"]
    
    # 1. Fetch user to verify current password
    user = get_user(username)
    if not user or not verify_password(payload.current_password, user["password_hash"]):
        raise HTTPException(status_code=400, detail="Invalid current password.")
        
    # 2. Update to new password
    success = update_user_password(username, payload.new_password)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to update password.")
        
    log_action(username, "Change Password", "User updated password successfully", request.client.host)
    return {"status": "success", "message": "Password updated successfully."}

@app.get("/api/logs")
def fetch_logs(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    logs = get_audit_logs(start_date=start_date, end_date=end_date)
    return {"status": "success", "logs": logs}

@app.get("/api/logs/export")
def export_logs_csv(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    logs = get_audit_logs(start_date=start_date, end_date=end_date)
    writer = pd.DataFrame(logs)
    if not writer.empty:
        writer = writer[['timestamp', 'username', 'action', 'details', 'ip_address']]
        writer.columns = ['Timestamp', 'Username', 'Action', 'Details', 'IP Address']
        csv_content = writer.to_csv(index=False, encoding='utf-8-sig')
    else:
        csv_content = "Timestamp,Username,Action,Details,IP Address\n"
        
    response = Response(content=csv_content, media_type="text/csv")
    response.headers["Content-Disposition"] = "attachment; filename=audit_logs.csv"
    return response

# --- CORE ENDPOINTS ---

@app.get("/api/partners")
def list_partners():
    """Retrieves a list of configured partner IDs, reports, and sources metadata."""
    try:
        loader = get_config_loader()
        
        # Build partners map
        partners_data = {}
        for name in loader.get_partner_names():
            config = loader._partners_config.get(name, {})
            partners_data[name] = {
                "name": config.get("name"),
                "attribute_option_combo": config.get("attribute_option_combo")
            }
            
        # Build reports map
        reports_data = {}
        for name, r_config in loader.get_reports().items():
            reports_data[name] = {
                "name": r_config.get("name"),
                "pivot_table_url": r_config.get("pivot_table_url"),
                "data_set": r_config.get("data_set"),
                "source_id": r_config.get("source_id", "")
            }
            
        # Build sources map (never expose passwords)
        sources_data = {}
        for source_id, s_config in loader.get_sources().items():
            sources_data[source_id] = {
                "name": s_config.get("name", ""),
                "base_url": s_config.get("base_url") or source_id,
                "username": s_config.get("username", "")
            }
            
        return {
            "status": "success",
            "partners": partners_data,
            "reports": reports_data,
            "sources": sources_data
        }
    except Exception as e:
        logger.error("Failed to retrieve partners and reports: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/health")
def run_health_checks():
    """Runs connectivity checks on the target destination DHIS2 and all registered source servers."""
    try:
        loader = get_config_loader()
        dest = loader.get_destination_config()
        
        # 1. Check destination connection
        dest_status = {"status": "Disconnected", "version": "N/A", "error": None}
        if dest.get("url"):
            try:
                dest_client = DHIS2Client(
                    base_url=dest["url"],
                    username=dest.get("username"),
                    password=dest.get("password"),
                    pat=dest.get("pat"),
                    verify_ssl=dest.get("verify_ssl", True),
                    timeout=5.0
                )
                res = dest_client.get("api/system/info")
                data = res.json()
                dest_status = {"status": "Connected", "version": data.get("version", "Unknown"), "error": None}
            except Exception as e:
                dest_status["error"] = str(e)
        else:
            dest_status["error"] = "No destination URL configured."

        # 2. Check connections to source servers (supports multiple credentials per server)
        source_statuses = {}
        for source_id, s_config in loader.get_sources().items():
            base_url = s_config.get("base_url", "") or source_id
            username = s_config.get("username", "")
            source_name = s_config.get("name", "")
            source_statuses[source_id] = {
                "status": "Disconnected",
                "version": "N/A",
                "error": None,
                "base_url": base_url,
                "username": username,
                "name": source_name
            }
            
            if base_url:
                try:
                    src_client = DHIS2Client(
                        base_url=base_url,
                        username=username,
                        password=s_config.get("password"),
                        verify_ssl=os.getenv("VERIFY_SSL", "true").lower() in ("true", "1"),
                        timeout=5.0
                    )
                    res = src_client.get("api/system/info")
                    data = res.json()
                    source_statuses[source_id].update({
                        "status": "Connected",
                        "version": data.get("version", "Unknown"),
                        "error": None
                    })
                except Exception as e:
                    source_statuses[source_id]["error"] = str(e)
            else:
                source_statuses[source_id]["error"] = "No base URL configured."
                
        return {
            "status": "success",
            "destination": dest_status,
            "sources": source_statuses
        }
    except Exception as e:
        logger.error("Failed running connection health checks: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/extract")
def extract_data(request: Request, payload: ExtractRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Executes the extraction process from the source server using report's pivot table URL for a period."""
    partner_id = payload.partner_id
    report_id = payload.report_id
    period = f"{payload.year}{payload.month}"
    
    logger.info("Extracting data for partner=%s, report=%s, period=%s", partner_id, report_id, period)
    try:
        loader = get_config_loader()
        
        # 1. Fetch Report config
        reports = loader.get_reports()
        if report_id not in reports:
            raise HTTPException(status_code=404, detail=f"Report '{report_id}' not found in configuration.")
            
        r_config = reports[report_id]
        pivot_table_url = r_config.get("pivot_table_url", "")
        if not pivot_table_url:
            raise HTTPException(status_code=400, detail="Pivot table URL is missing in the report configuration.")
            
        # Parse host domain base URL dynamically from Pivot Table URL
        parsed_url = urlparse(pivot_table_url)
        if not parsed_url.scheme or not parsed_url.netloc:
            raise HTTPException(
                status_code=400, 
                detail=f"Invalid Pivot Table URL: '{pivot_table_url}'. It must be a complete URL (including http:// or https://)."
            )
            
        base_url = f"{parsed_url.scheme}://{parsed_url.netloc}"
        
        # Resolve source credentials:
        # 1) Explicit payload.source_id, 2) Report's configured source_id, 3) Fallback match by base_url
        sources = loader.get_sources()
        selected_source_id = (payload.source_id or "").strip() or (r_config.get("source_id") or "").strip()
        source_config = None
        resolved_source_id = None

        if selected_source_id:
            if selected_source_id in sources:
                source_config = sources[selected_source_id]
                resolved_source_id = selected_source_id
            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"Configured source credential '{selected_source_id}' was not found in Settings."
                )
        else:
            norm_base = base_url.lower().rstrip("/")
            for s_key, s_conf in sources.items():
                s_base = (s_conf.get("base_url") or s_key).lower().rstrip("/")
                if s_base == norm_base:
                    source_config = s_conf
                    resolved_source_id = s_key
                    break
                
        if not source_config:
            raise HTTPException(
                status_code=400, 
                detail=f"No server credentials configured in Settings for source domain: '{base_url}'"
            )
            
        # Instantiate client using matched source server credentials
        client_base_url = (source_config.get("base_url") or base_url).rstrip("/")
        client = DHIS2Client(
            base_url=client_base_url,
            username=source_config.get("username"),
            password=source_config.get("password"),
            verify_ssl=os.getenv("VERIFY_SSL", "true").lower() in ("true", "1")
        )
        
        # Pull raw CSV from Analytics
        raw_df = extract_partner_data(client, pivot_table_url, period)
        
        # 2. Fetch Partner mapping and destination settings
        partner_config = loader.get_partner_config(partner_id)
        
        # Store state in memory
        active_state[partner_id] = {
            "raw_df": raw_df,
            "transformed_df": None,
            "validation_report": None,
            "period": period,
            "partner_config": partner_config,
            "report_id": report_id,
            "source_id": resolved_source_id
        }
        
        unique_de = raw_df['data_element'].nunique() if not raw_df.empty else 0
        unique_ou = raw_df['org_unit'].nunique() if not raw_df.empty else 0
        
        log_action(
            current_user["username"],
            "Extract Data",
            f"Extracted partner={partner_id}, report={report_id}, source={resolved_source_id}, period={period} (Count={len(raw_df)})",
            request.client.host
        )
        
        return {
            "status": "success",
            "records_extracted": len(raw_df),
            "unique_org_units": unique_ou,
            "unique_data_elements": unique_de,
            "source_id": resolved_source_id,
            "source_username": source_config.get("username", "")
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Extraction failed: %s", e)
        raise HTTPException(status_code=500, detail=f"Extraction failed: {str(e)}")

@app.post("/api/validate")
def validate_data(request: Request, payload: ValidateRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Runs data mappings translation and performs validation constraints on UIDs."""
    partner_id = payload.partner_id
    
    if partner_id not in active_state or active_state[partner_id]["raw_df"] is None:
        raise HTTPException(status_code=400, detail="Data must be extracted before running validation.")
        
    state = active_state[partner_id]
    
    try:
        loader = get_config_loader()
        report_id = state.get("report_id")
        report_config = loader.get_reports().get(report_id, {})
        data_set_uid = report_config.get("data_set", "")
        
        # Always reload fresh partner config and mappings.xlsx from disk
        partner_config = loader.get_partner_config(partner_id)
        state["partner_config"] = partner_config
        partner_config = partner_config.copy()
        if "destination" not in partner_config:
            partner_config["destination"] = {}
        partner_config["destination"]["attribute_option_combo"] = partner_config.get("attribute_option_combo", "")
        partner_config["destination"]["data_set"] = data_set_uid

        # 1. Run Mappings Transformation
        transformed_df = transform_partner_data(state["raw_df"], partner_config)
        state["transformed_df"] = transformed_df
        
        # 2. Run Mappings Validation
        report = validate_transformed_data(transformed_df, partner_config)
        state["validation_report"] = report
        
        summary = report.summary()
        
        # Generate missing template file automatically in the background if validation found unmapped UIDs
        has_missing = len(report.missing_data_elements) > 0 or len(report.missing_organisation_units) > 0
        if has_missing:
            generate_template_with_missing_keys(partner_id, state)
            
        # Compile a data preview to render in the UI table (limit 15 rows)
        preview_data = []
        if not transformed_df.empty:
            preview_cols = [
                'source_data_element', 'dest_data_element',
                'source_org_unit', 'dest_org_unit',
                'value'
            ]
            preview_data = transformed_df[preview_cols].head(15).fillna("").to_dict(orient="records")
            
        log_action(
            current_user["username"],
            "Validate Mappings",
            (
                f"Validated partner={partner_id} (IsValid={summary['is_valid']}, "
                f"MappedRecords={summary['mapped_records_count']}/{summary['total_records']}, "
                f"MappedOU={summary['mapped_ou_count']}/{summary['total_ou_count']}, "
                f"MissingDE={summary['missing_de_count']}, MissingOU={summary['missing_ou_count']})"
            ),
            request.client.host
        )
            
        return {
            "status": "success",
            "is_valid": summary["is_valid"],
            "can_partial_import": summary["can_partial_import"],
            "total_records": summary["total_records"],
            "mapped_records_count": summary["mapped_records_count"],
            "unmapped_records_count": summary["unmapped_records_count"],
            "total_de_count": summary["total_de_count"],
            "mapped_de_count": summary["mapped_de_count"],
            "missing_de_count": summary["missing_de_count"],
            "missing_de_list": summary["missing_de_list"],
            "total_ou_count": summary["total_ou_count"],
            "mapped_ou_count": summary["mapped_ou_count"],
            "missing_ou_count": summary["missing_ou_count"],
            "missing_ou_list": summary["missing_ou_list"],
            "invalid_periods_count": summary["invalid_periods_count"],
            "invalid_periods_list": summary["invalid_periods_list"],
            "empty_values_count": summary["empty_values_count"],
            "errors": summary["errors"],
            "preview": preview_data,
            "has_missing_mappings": has_missing
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Validation failed: %s", e)
        raise HTTPException(status_code=500, detail=f"Validation failed: {str(e)}")

@app.post("/api/dry-run")
def dry_run_import(request: Request, payload: DryRunRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Performs a simulated dry-run import to the target DHIS2 server."""
    partner_id = payload.partner_id
    ignore_missing = payload.ignore_missing_mappings
    
    if partner_id not in active_state or active_state[partner_id]["transformed_df"] is None:
        raise HTTPException(status_code=400, detail="Data must be extracted and validated before running Dry Run.")
        
    state = active_state[partner_id]
    
    try:
        loader = get_config_loader()
        dest = loader.get_destination_config()
        dest_client = DHIS2Client(
            base_url=dest["url"],
            username=dest.get("username"),
            password=dest.get("password"),
            pat=dest.get("pat"),
            verify_ssl=dest.get("verify_ssl", True)
        )
        
        # Get active report dataset UID mapping
        report_id = state.get("report_id")
        report_config = loader.get_reports().get(report_id, {})
        data_set_uid = report_config.get("data_set", "")
        
        partner_config = state["partner_config"].copy()
        if "destination" not in partner_config:
            partner_config["destination"] = {}
        partner_config["destination"]["attribute_option_combo"] = partner_config.get("attribute_option_combo", "")
        partner_config["destination"]["data_set"] = data_set_uid

        res = import_to_dhis2(
            dest_client=dest_client,
            transformed_df=state["transformed_df"],
            partner_config=partner_config,
            dry_run=True,
            ignore_missing_mappings=ignore_missing
        )

        if res.get("status") == "BLOCKED":
            raise HTTPException(status_code=400, detail=res.get("message", "Dry run blocked by validation rules."))
        
        log_action(
            current_user["username"],
            "Simulate Import",
            f"Dry run simulated partner={partner_id}, report={report_id} (Status={res.get('status')}, Mapped={res.get('records_transformed')}/{res.get('records_extracted')})",
            request.client.host
        )
        
        return {
            "status": "success",
            "import_status": res.get("status"),
            "records_extracted": res.get("records_extracted"),
            "records_transformed": res.get("records_transformed"),
            "skipped_records": res.get("skipped_records", 0),
            "total_records": res.get("payload_preview", {}).get("dataValuesCount", 0),
            "will_mark_complete": res.get("will_mark_complete"),
            "validation_report": res.get("validation_report", {}),
            "message": res.get("message", "")
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Dry run failed: %s", e)
        raise HTTPException(status_code=500, detail=f"Dry Run failed: {str(e)}")

@app.post("/api/import")
def live_import(request: Request, payload: ImportRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Performs the live import to write records to the target DHIS2 server."""
    partner_id = payload.partner_id
    ignore_missing = payload.ignore_missing_mappings
    mark_complete = payload.mark_as_complete
    
    if partner_id not in active_state or active_state[partner_id]["transformed_df"] is None:
        raise HTTPException(status_code=400, detail="Data must be extracted and validated before running Import.")
        
    state = active_state[partner_id]
    
    try:
        loader = get_config_loader()
        dest = loader.get_destination_config()
        dest_client = DHIS2Client(
            base_url=dest["url"],
            username=dest.get("username"),
            password=dest.get("password"),
            pat=dest.get("pat"),
            verify_ssl=dest.get("verify_ssl", True)
        )
        
        report_id = state.get("report_id")
        report_config = loader.get_reports().get(report_id, {})
        data_set_uid = report_config.get("data_set", "")
        
        partner_config = state["partner_config"].copy()
        if "destination" not in partner_config:
            partner_config["destination"] = {}
        partner_config["destination"]["attribute_option_combo"] = partner_config.get("attribute_option_combo", "")
        partner_config["destination"]["data_set"] = data_set_uid
 
        res = import_to_dhis2(
            dest_client=dest_client,
            transformed_df=state["transformed_df"],
            partner_config=partner_config,
            dry_run=False,
            ignore_missing_mappings=ignore_missing,
            mark_as_complete=mark_complete
        )

        if res.get("status") == "BLOCKED":
            raise HTTPException(status_code=400, detail=res.get("message", "Import blocked by validation rules."))
        if res.get("status") == "ERROR":
            raise HTTPException(status_code=500, detail=res.get("message", "Import failed with an error."))
        
        counts = res.get("import_count", {})
        log_action(
            current_user["username"],
            "Live Import",
            (
                f"Imported partner={partner_id}, report={report_id} "
                f"(Status={res.get('status')}, Submitted={res.get('total_records', 0)}/{res.get('records_extracted', 0)}, "
                f"Imported={counts.get('imported', 0)}, Updated={counts.get('updated', 0)}, Ignored={counts.get('ignored', 0)})"
            ),
            request.client.host
        )
        
        return {
            "status": "success",
            "import_status": res.get("status"),
            "message": res.get("message"),
            "total_records": res.get("total_records", 0),
            "records_extracted": res.get("records_extracted", 0),
            "skipped_records": res.get("skipped_records", 0),
            "import_count": res.get("import_count", {}),
            "completion_report": res.get("completion_report", {}),
            "conflicts": res.get("conflicts", []),
            "validation_report": res.get("validation_report", {})
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Import failed: %s", e)
        raise HTTPException(status_code=500, detail=f"Import failed: {str(e)}")

# --- CONFIGURATIONS AND SETTINGS ENDPOINTS ---

@app.get("/api/settings")
def get_settings(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Reads current credentials and system variables securely."""
    try:
        load_dotenv(os.path.join(PROJECT_ROOT, ".env"), override=True)
        loader = get_config_loader()
        
        settings = {
            "destination_url": os.getenv("DESTINATION_DHIS2_URL") or "",
            "destination_username": os.getenv("DESTINATION_DHIS2_USERNAME") or "",
            "destination_password": os.getenv("DESTINATION_DHIS2_PASSWORD") or "",
            "destination_pat": os.getenv("DESTINATION_DHIS2_PAT") or "",
            "verify_ssl": (os.getenv("VERIFY_SSL") or "true").lower() in ("true", "1", "yes"),
            "partners": loader._partners_config,
            "reports": loader._reports_config,
            "sources": loader._sources_config
        }
        return {"status": "success", "settings": settings}
    except Exception as e:
        logger.error("Failed to read settings: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/settings")
def update_settings(request: Request, settings: SettingsUpdate, current_user: Dict[str, Any] = Depends(get_admin_user)):
    """Saves updated credentials to .env and updates config yaml dynamically."""
    try:
        # 1. Update destination in .env
        env_dict = {
            "DESTINATION_DHIS2_URL": settings.destination_url,
            "DESTINATION_DHIS2_USERNAME": settings.destination_username,
            "DESTINATION_DHIS2_PASSWORD": settings.destination_password,
            "DESTINATION_DHIS2_PAT": settings.destination_pat or "",
            "VERIFY_SSL": "true" if settings.verify_ssl else "false"
        }
        save_env_variables(env_dict)
        
        # 2. Save partners, reports, and sources to local_config.yaml
        loader = get_config_loader()
        loader._partners_config = settings.partners
        loader._reports_config = settings.reports
        loader._sources_config = settings.sources
        loader.save_local_config()
            
        logger.info("Successfully persisted settings changes to local_config.yaml.")
        log_action(
            current_user["username"],
            "Save Settings",
            f"Updated Central destination URL and system settings configurations",
            request.client.host
        )
        return {"status": "success", "message": "Settings updated successfully."}
    except Exception as e:
        logger.error("Failed to save settings: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

# --- MAPPINGS MANAGEMENT ENDPOINTS ---

@app.get("/api/mapping/info")
def get_mapping_info(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Returns metadata and loaded mapping counts for the active global mappings.xlsx file."""
    try:
        loader = get_config_loader()
        target_path = os.path.join(loader.mappings_dir, "mappings.xlsx")
        if not os.path.exists(target_path):
            return {
                "status": "success",
                "exists": False,
                "data_elements_count": 0,
                "organisation_units_count": 0,
                "last_modified": None,
                "file_size_bytes": 0
            }

        mappings = loader._load_excel_mappings(target_path)
        stat = os.stat(target_path)
        last_mod = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")

        return {
            "status": "success",
            "exists": True,
            "data_elements_count": len(mappings.get("data_elements", {})),
            "organisation_units_count": len(mappings.get("organisation_units", {})),
            "last_modified": last_mod,
            "file_size_bytes": stat.st_size
        }
    except Exception as e:
        logger.error("Failed to read mapping info: %s", e)
        raise HTTPException(status_code=500, detail=f"Failed to read mapping file info: {str(e)}")

@app.post("/api/mapping/upload")
async def upload_mapping_file(request: Request, file: UploadFile = File(...), current_user: Dict[str, Any] = Depends(get_current_user)):
    """Handles Excel/CSV mapping upload, validates content, atomically replaces mappings.xlsx, and refreshes active state."""
    tmp_raw_path = None
    tmp_xlsx_path = None
    try:
        loader = get_config_loader()
        os.makedirs(loader.mappings_dir, exist_ok=True)
        target_path = os.path.join(loader.mappings_dir, "mappings.xlsx")

        contents = await file.read()
        if not contents:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")

        filename = (file.filename or "mappings.xlsx").strip()
        ext = os.path.splitext(filename)[1].lower()
        token = uuid.uuid4().hex[:8]
        tmp_xlsx_path = os.path.join(loader.mappings_dir, f".mappings_upload_{token}.xlsx")

        if ext == ".csv":
            tmp_raw_path = os.path.join(loader.mappings_dir, f".mappings_upload_{token}.csv")
            with open(tmp_raw_path, "wb") as f:
                f.write(contents)
            parsed = loader._load_csv_mappings(tmp_raw_path)
            de_rows = [{"Source UID": k, "Destination UID": v, "Name": ""} for k, v in parsed["data_elements"].items()]
            ou_rows = [{"Source UID": k, "Destination UID": v, "Name": "", "District": "", "Province": "", "Country": ""} for k, v in parsed["organisation_units"].items()]
            with pd.ExcelWriter(tmp_xlsx_path, engine="openpyxl") as writer:
                pd.DataFrame(de_rows, columns=["Source UID", "Destination UID", "Name"]).to_excel(writer, sheet_name="data_elements", index=False)
                pd.DataFrame(ou_rows, columns=["Source UID", "Destination UID", "Name", "District", "Province", "Country"]).to_excel(writer, sheet_name="organisation_units", index=False)
        elif ext in (".xlsx", ".xls", ""):
            with open(tmp_xlsx_path, "wb") as f:
                f.write(contents)
            try:
                parsed = loader._load_excel_mappings(tmp_xlsx_path)
            except Exception as parse_err:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid Excel mapping file '{filename}': {str(parse_err)}"
                )
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported file format '{ext}'. Please upload an .xlsx, .xls, or .csv file.")

        # Atomically replace mappings.xlsx
        try:
            os.replace(tmp_xlsx_path, target_path)
            tmp_xlsx_path = None
        except PermissionError:
            raise HTTPException(
                status_code=409,
                detail="Cannot update mappings.xlsx because it is open in another program (e.g. Excel). Please close the file and try uploading again."
            )

        de_count = len(parsed.get("data_elements", {}))
        ou_count = len(parsed.get("organisation_units", {}))
        stat = os.stat(target_path)
        last_mod = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")

        logger.info(
            "Global mapping file uploaded and written to %s (DEs=%d, OUs=%d)",
            target_path, de_count, ou_count
        )
        
        # Clear cached transform state and reload fresh mappings for every active partner
        fresh_loader = get_config_loader()
        for partner_id in list(active_state.keys()):
            active_state[partner_id]["transformed_df"] = None
            active_state[partner_id]["validation_report"] = None
            try:
                active_state[partner_id]["partner_config"] = fresh_loader.get_partner_config(partner_id)
            except KeyError:
                pass
            
        log_action(
            current_user["username"],
            "Upload Mappings",
            f"Uploaded new global Excel mappings.xlsx file: {filename} (DEs={de_count}, OUs={ou_count})",
            request.client.host
        )
        return {
            "status": "success",
            "message": f"Global mappings.xlsx updated successfully ({de_count} Data Elements, {ou_count} Organisation Units loaded).",
            "filename": filename,
            "data_elements_count": de_count,
            "organisation_units_count": ou_count,
            "last_modified": last_mod
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to upload mapping file: %s", e)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        for p in (tmp_raw_path, tmp_xlsx_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

@app.get("/api/mapping/download")
@app.get("/api/mapping/download/{partner_id}")
def download_mapping_file(request: Request, partner_id: Optional[str] = None, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Serves the global mappings.xlsx file for editing without browser caching."""
    try:
        loader = get_config_loader()
        target_path = os.path.join(loader.mappings_dir, "mappings.xlsx")
        if not os.path.exists(target_path):
            raise HTTPException(status_code=404, detail="Global mapping file mappings.xlsx not found.")
            
        log_action(
            current_user["username"],
            "Download Mappings",
            f"Downloaded global Excel mappings.xlsx file" + (f" for partner {partner_id}" if partner_id else ""),
            request.client.host
        )
        return FileResponse(
            path=target_path,
            filename="mappings.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0"
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed downloading mappings.xlsx: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

# --- HELPER UTILITIES ---

def save_env_variables(vars_dict: dict):
    """Updates key-value credentials in the project-level .env file."""
    env_path = os.path.join(PROJECT_ROOT, ".env")
    lines = []
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
            
    updated_keys = set()
    new_lines = []
    
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, val = stripped.split("=", 1)
            key = key.strip()
            if key in vars_dict:
                new_lines.append(f"{key}={vars_dict[key]}\n")
                updated_keys.add(key)
                continue
        new_lines.append(line)
        
    for key, val in vars_dict.items():
        if key not in updated_keys:
            new_lines.append(f"{key}={val}\n")
            
    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)
    logger.info("Saved credentials to .env")

def generate_template_with_missing_keys(partner_id: str, state: dict):
    """Non-destructively appends newly discovered unmapped source UIDs to mappings.xlsx, preserving all existing columns (e.g. District, Province, Country) and rows."""
    tmp_path = None
    try:
        loader = get_config_loader()
        mapping_path = os.path.join(loader.mappings_dir, "mappings.xlsx")
        report = state["validation_report"]
        partner_config = state["partner_config"]
        
        current_de_map = partner_config["mappings"].get("data_elements", {})
        current_ou_map = partner_config["mappings"].get("organisation_units", {})

        default_de_cols = ["Source UID", "Destination UID", "Name"]
        default_ou_cols = ["Source UID", "Destination UID", "Name", "District", "Province", "Country"]

        de_columns = list(default_de_cols)
        ou_columns = list(default_ou_cols)
        de_src_col, de_dst_col = "Source UID", "Destination UID"
        ou_src_col, ou_dst_col = "Source UID", "Destination UID"

        # Preserve ALL existing rows and columns (including District, Province, Country, and any custom columns)
        existing_de_rows = {}
        existing_ou_rows = {}
        extra_sheets = {}

        def _clean_cell(val) -> str:
            if pd.isna(val):
                return ""
            s = str(val).strip()
            return "" if s.lower() in ("nan", "none", "null") else s

        def _detect_src_dst_cols(cols):
            cols_clean = [str(c).lower().strip() for c in cols]
            s_col = None
            d_col = None
            for i, col in enumerate(cols_clean):
                if s_col is None and ("source" in col or "src" in col):
                    s_col = cols[i]
                elif d_col is None and ("dest" in col or "target" in col or "dst" in col):
                    d_col = cols[i]
            if s_col is None and len(cols) >= 1:
                s_col = cols[0]
            if d_col is None and len(cols) >= 2:
                d_col = cols[1]
            return s_col, d_col
        
        if os.path.exists(mapping_path):
            try:
                with pd.ExcelFile(mapping_path) as xl:
                    for sheet_name in xl.sheet_names:
                        norm = sheet_name.lower().strip().replace(" ", "_")
                        if "data_element" in norm:
                            df_de = xl.parse(sheet_name, dtype=str)
                            cols = [str(c).strip() for c in df_de.columns]
                            if cols:
                                df_de.columns = cols
                                de_columns = list(cols)
                                s_col, d_col = _detect_src_dst_cols(de_columns)
                                if s_col:
                                    de_src_col = s_col
                                if d_col:
                                    de_dst_col = d_col
                            for _, row in df_de.iterrows():
                                src = _clean_cell(row.get(de_src_col, ""))
                                if not src:
                                    continue
                                existing_de_rows[src] = {col: _clean_cell(row.get(col, "")) for col in de_columns}
                        elif "organisation_unit" in norm or "organization_unit" in norm or "org_unit" in norm:
                            df_ou = xl.parse(sheet_name, dtype=str)
                            cols = [str(c).strip() for c in df_ou.columns]
                            if cols:
                                df_ou.columns = cols
                                ou_columns = list(cols)
                                s_col, d_col = _detect_src_dst_cols(ou_columns)
                                if s_col:
                                    ou_src_col = s_col
                                if d_col:
                                    ou_dst_col = d_col
                            for _, row in df_ou.iterrows():
                                src = _clean_cell(row.get(ou_src_col, ""))
                                if not src:
                                    continue
                                existing_ou_rows[src] = {col: _clean_cell(row.get(col, "")) for col in ou_columns}
                        else:
                            extra_sheets[sheet_name] = xl.parse(sheet_name, dtype=str)
            except Exception as e:
                logger.warning("Could not read existing mapping details: %s", e)

        def _blank_row(cols, src_col, dst_col, src_val, dst_val=""):
            row_dict = {col: "" for col in cols}
            row_dict[src_col] = src_val
            if dst_col in row_dict:
                row_dict[dst_col] = dst_val
            return row_dict

        # Ensure all currently mapped items are represented
        for src, dst in current_de_map.items():
            if src not in existing_de_rows:
                existing_de_rows[src] = _blank_row(de_columns, de_src_col, de_dst_col, src, dst)
        for src, dst in current_ou_map.items():
            if src not in existing_ou_rows:
                existing_ou_rows[src] = _blank_row(ou_columns, ou_src_col, ou_dst_col, src, dst)

        # Append only truly new unmapped UIDs
        added_de = 0
        for src in sorted(report.missing_data_elements):
            if src not in existing_de_rows:
                existing_de_rows[src] = _blank_row(de_columns, de_src_col, de_dst_col, src)
                added_de += 1

        added_ou = 0
        for src in sorted(report.missing_organisation_units):
            if src not in existing_ou_rows:
                existing_ou_rows[src] = _blank_row(ou_columns, ou_src_col, ou_dst_col, src)
                added_ou += 1

        # Skip rewriting file if nothing new needs to be added
        if added_de == 0 and added_ou == 0 and os.path.exists(mapping_path):
            logger.info("All missing UIDs are already listed in %s; skipping rewrite.", mapping_path)
            return

        de_df = pd.DataFrame(list(existing_de_rows.values()), columns=de_columns)
        ou_df = pd.DataFrame(list(existing_ou_rows.values()), columns=ou_columns)

        tmp_path = os.path.join(loader.mappings_dir, f".mappings_template_{uuid.uuid4().hex[:8]}.xlsx")
        with pd.ExcelWriter(tmp_path, engine="openpyxl") as writer:
            de_df.to_excel(writer, sheet_name="data_elements", index=False)
            ou_df.to_excel(writer, sheet_name="organisation_units", index=False)
            for sheet_name, extra_df in extra_sheets.items():
                extra_df.to_excel(writer, sheet_name=sheet_name, index=False)

        os.replace(tmp_path, mapping_path)
        tmp_path = None
        logger.info("Auto-updated missing mappings template at %s (+%d DEs, +%d OUs)", mapping_path, added_de, added_ou)
    except PermissionError:
        logger.warning("Skipped auto-updating mappings.xlsx because it is open in another program.")
    except Exception as e:
        logger.error("Background template generation failed: %s", e)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

# Serve single-page app HTML
@app.get("/")
def get_index():
    """Serves the main single-page application dashboard interface."""
    static_index = os.path.join(PROJECT_ROOT, "src", "web", "index.html")
    if os.path.exists(static_index):
        return FileResponse(static_index)
    else:
        return JSONResponse(status_code=404, content={"message": "Frontend assets not found. Run setup tasks."})

# Mount the static assets directory under /static
web_dir = os.path.join(PROJECT_ROOT, "src", "web")
if os.path.exists(web_dir):
    app.mount("/static", StaticFiles(directory=web_dir), name="static")
