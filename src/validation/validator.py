import re
import logging
import pandas as pd
from typing import Dict, Any, List, Set, Optional

logger = logging.getLogger(__name__)

class ValidationReport:
    """
    Represents the output of the data validation process.
    Stores mapped/missing counts, invalid entries, and flags critical vs partial-import status.
    """
    def __init__(self):
        self.total_records: int = 0
        self.mapped_records_count: int = 0
        self.unmapped_records_count: int = 0
        self.total_data_elements: Set[str] = set()
        self.mapped_data_elements: Set[str] = set()
        self.missing_data_elements: Set[str] = set()
        self.total_organisation_units: Set[str] = set()
        self.mapped_organisation_units: Set[str] = set()
        self.missing_organisation_units: Set[str] = set()
        self.invalid_periods: Set[str] = set()
        self.empty_values_count: int = 0
        self.errors: List[str] = []

    @property
    def is_valid(self) -> bool:
        """
        Returns True if there are no critical errors and 100% of records are mapped.
        """
        return (
            len(self.missing_data_elements) == 0 and
            len(self.missing_organisation_units) == 0 and
            len(self.invalid_periods) == 0 and
            len(self.errors) == 0
        )

    @property
    def can_partial_import(self) -> bool:
        """
        Returns True if there are no critical configuration errors and at least one
        fully mapped record is ready to be transferred to the destination server.
        """
        return len(self.errors) == 0 and self.mapped_records_count > 0

    def summary(self) -> Dict[str, Any]:
        """Returns a summarized dictionary of findings."""
        return {
            "is_valid": self.is_valid,
            "can_partial_import": self.can_partial_import,
            "total_records": self.total_records,
            "mapped_records_count": self.mapped_records_count,
            "unmapped_records_count": self.unmapped_records_count,
            "total_de_count": len(self.total_data_elements),
            "mapped_de_count": len(self.mapped_data_elements),
            "missing_de_count": len(self.missing_data_elements),
            "missing_de_list": sorted(list(self.missing_data_elements)),
            "total_ou_count": len(self.total_organisation_units),
            "mapped_ou_count": len(self.mapped_organisation_units),
            "missing_ou_count": len(self.missing_organisation_units),
            "missing_ou_list": sorted(list(self.missing_organisation_units)),
            "invalid_periods_count": len(self.invalid_periods),
            "invalid_periods_list": sorted(list(self.invalid_periods)),
            "empty_values_count": self.empty_values_count,
            "errors": self.errors
        }


def validate_transformed_data(df: pd.DataFrame, partner_config: Dict[str, Any]) -> ValidationReport:
    """
    Validates a transformed DataFrame before importing into the destination instance.
    Checks for missing mappings, empty values, invalid periods, and config completeness,
    while also tracking how many Org Units, Data Elements, and records are already mapped.
    """
    report = ValidationReport()
    partner_name = partner_config.get("name", "Unknown Partner")
    logger.info("Validating transformed data for partner: %s", partner_name)

    # 1. Validate Partner Configuration attributes
    dest_config = partner_config.get("destination", {})
    dataset_uid = dest_config.get("data_set")
    aoc_uid = dest_config.get("attribute_option_combo")

    if not dataset_uid:
        report.errors.append("Destination dataset ID (data_set) is missing in configuration.")
    if not aoc_uid:
        report.errors.append("Destination Attribute Option Combo ID (attribute_option_combo) is missing in configuration.")

    if df.empty:
        report.errors.append("The dataset is empty. Nothing to import.")
        return report

    report.total_records = len(df)

    # 2. Check mapped vs missing mappings
    de_mapped_mask = df['dest_data_element'].notna() & (df['dest_data_element'].astype(str).str.strip() != '')
    ou_mapped_mask = df['dest_org_unit'].notna() & (df['dest_org_unit'].astype(str).str.strip() != '')

    report.mapped_data_elements = {
        str(x).strip() for x in df.loc[de_mapped_mask, 'source_data_element'].dropna().unique() if str(x).strip()
    }
    report.missing_data_elements = {
        str(x).strip() for x in df.loc[~de_mapped_mask, 'source_data_element'].dropna().unique() if str(x).strip()
    }
    report.total_data_elements = report.mapped_data_elements | report.missing_data_elements

    if report.missing_data_elements:
        logger.warning("Found %d rows with missing Data Element mappings.", int((~de_mapped_mask).sum()))

    report.mapped_organisation_units = {
        str(x).strip() for x in df.loc[ou_mapped_mask, 'source_org_unit'].dropna().unique() if str(x).strip()
    }
    report.missing_organisation_units = {
        str(x).strip() for x in df.loc[~ou_mapped_mask, 'source_org_unit'].dropna().unique() if str(x).strip()
    }
    report.total_organisation_units = report.mapped_organisation_units | report.missing_organisation_units

    if report.missing_organisation_units:
        logger.warning("Found %d rows with missing Organisation Unit mappings.", int((~ou_mapped_mask).sum()))

    # 3. Validate values, periods, and count transferable mapped records
    period_pattern = re.compile(r"^\d{6}$") # YYYYMM format
    mapped_records = 0

    for idx, row in df.iterrows():
        val = str(row['value']).strip()
        val_valid = bool(val) and val.lower() not in ('nan', 'none', 'null')
        if not val_valid:
            report.empty_values_count += 1

        pe = str(row['period']).strip()
        pe_valid = bool(period_pattern.match(pe))
        if not pe_valid:
            report.invalid_periods.add(pe)

        if bool(de_mapped_mask.loc[idx]) and bool(ou_mapped_mask.loc[idx]) and val_valid and pe_valid:
            mapped_records += 1

    report.mapped_records_count = mapped_records
    report.unmapped_records_count = report.total_records - mapped_records

    if report.invalid_periods:
        logger.warning("Found invalid DHIS2 periods: %s", report.invalid_periods)

    if report.empty_values_count > 0:
        logger.warning("Found %d rows with empty values.", report.empty_values_count)

    logger.info(
        "Validation completed. Safe to import (100%%): %s. Can partial import: %s. "
        "Mapped records: %d/%d. Mapped OUs: %d/%d. Mapped DEs: %d/%d. Errors: %d.",
        report.is_valid,
        report.can_partial_import,
        report.mapped_records_count,
        report.total_records,
        len(report.mapped_organisation_units),
        len(report.total_organisation_units),
        len(report.mapped_data_elements),
        len(report.total_data_elements),
        len(report.errors)
    )

    return report
