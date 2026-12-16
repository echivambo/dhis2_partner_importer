import unittest
from unittest.mock import patch, MagicMock
import pandas as pd
import requests

from src.utils.periods import to_dhis2_period, to_human_period
from src.dhis2.analytics import normalize_columns, extract_partner_data
from src.transformation.transformer import transform_partner_data
from src.validation.validator import validate_transformed_data
from src.dhis2.importer import create_data_value_set_payload, import_to_dhis2
from src.dhis2.client import DHIS2Client, DHIS2AuthError, DHIS2HTTPError, DHIS2ConnectionError

class TestDHIS2Pipeline(unittest.TestCase):

    def setUp(self):
        # Configure a standard partner configuration dictionary for testing
        self.partner_config = {
            "name": "TEST-PARTNER",
            "source": {
                "base_url": "https://source.dhis2.org",
                "analytics_url": "https://source.dhis2.org/api/analytics.csv?pe={period}&dx=DE_SRC_1"
            },
            "destination": {
                "data_set": "DS_DEST_123",
                "attribute_option_combo": "AOC_DEST_456"
            },
            "mappings": {
                "data_elements": {
                    "DE_SRC_1": "DE_DST_1",
                    "DE_SRC_2": "DE_DST_2"
                },
                "organisation_units": {
                    "OU_SRC_1": "OU_DST_1"
                },
                "category_option_combos": {
                    "default": "DEFAULT_COC"
                }
            }
        }

    # 1. Period Conversion & Invalid Periods
    def test_period_conversion(self):
        self.assertEqual(to_dhis2_period("January 2026"), "202601")
        self.assertEqual(to_dhis2_period("Janeiro 2026"), "202601")
        self.assertEqual(to_dhis2_period("2026-02"), "202602")
        self.assertEqual(to_dhis2_period("202603"), "202603")
        
        # Test human format extraction
        self.assertEqual(to_human_period("202601", "en"), "January 2026")
        self.assertEqual(to_human_period("202601", "pt"), "Janeiro 2026")
        
        # Invalid period formats
        with self.assertRaises(ValueError):
            to_dhis2_period("2026-13")
        with self.assertRaises(ValueError):
            to_dhis2_period("NotMonth 2026")
        with self.assertRaises(ValueError):
            to_dhis2_period("")

    # 2. URL Generation
    def test_url_generation(self):
        url_template = self.partner_config["source"]["analytics_url"]
        period = "202601"
        compiled = url_template.replace("{period}", period)
        self.assertIn("pe=202601", compiled)
        self.assertNotIn("{period}", compiled)

    # 3. Data Element & Org Unit Mappings (Transformer)
    def test_mappings(self):
        raw_data = pd.DataFrame({
            "data_element": ["DE_SRC_1", "DE_SRC_2"],
            "org_unit": ["OU_SRC_1", "OU_SRC_1"],
            "period": ["202601", "202601"],
            "value": [10, 20]
        })
        transformed = transform_partner_data(raw_data, self.partner_config)
        
        self.assertEqual(transformed.loc[0, "dest_data_element"], "DE_DST_1")
        self.assertEqual(transformed.loc[1, "dest_data_element"], "DE_DST_2")
        self.assertEqual(transformed.loc[0, "dest_org_unit"], "OU_DST_1")
        self.assertEqual(transformed.loc[0, "dest_attribute_option_combo"], "AOC_DEST_456")

    # 4. Missing Mapping Detection (Validator)
    def test_missing_mapping_detection(self):
        raw_data = pd.DataFrame({
            "data_element": ["DE_SRC_1", "DE_SRC_UNMAPPED"],
            "org_unit": ["OU_SRC_UNMAPPED", "OU_SRC_1"],
            "period": ["202601", "202601"],
            "value": [10, 20]
        })
        transformed = transform_partner_data(raw_data, self.partner_config)
        report = validate_transformed_data(transformed, self.partner_config)
        
        self.assertFalse(report.is_valid)
        self.assertIn("DE_SRC_UNMAPPED", report.missing_data_elements)
        self.assertIn("OU_SRC_UNMAPPED", report.missing_organisation_units)

    # 5. Data Value Set Generation (Payload)
    def test_data_value_set_payload(self):
        transformed = pd.DataFrame({
            "dest_data_element": ["DE_DST_1"],
            "dest_org_unit": ["OU_DST_1"],
            "period": ["202601"],
            "dest_category_option_combo": ["DEFAULT_COC"],
            "dest_attribute_option_combo": ["AOC_DEST_456"],
            "value": ["10"]
        })
        payload = create_data_value_set_payload(transformed, "DS_DEST_123", "AOC_DEST_456")
        
        self.assertEqual(payload["dataSet"], "DS_DEST_123")
        self.assertEqual(len(payload["dataValues"]), 1)
        self.assertEqual(payload["dataValues"][0]["dataElement"], "DE_DST_1")
        self.assertEqual(payload["dataValues"][0]["orgUnit"], "OU_DST_1")
        self.assertEqual(payload["dataValues"][0]["value"], "10")

    # 6. HTTP and Auth Client Errors (Mocked calls)
    @patch('requests.Session.request')
    def test_client_auth_failure(self, mock_request):
        # Mock 401 Unauthorized
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_request.return_value = mock_response
        
        client = DHIS2Client(base_url="https://play.dhis2.org/2.40.0", username="admin", password="wrongpassword")
        with self.assertRaises(DHIS2AuthError):
            client.get("api/me")

    @patch('requests.Session.request')
    def test_client_http_error(self, mock_request):
        # Mock 500 Internal Server Error
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "Internal Server Error"
        # Simulate raise_for_status raising HTTPError
        mock_response.raise_for_status.side_effect = requests.exceptions.HTTPError("500 Error")
        mock_request.return_value = mock_response
        
        client = DHIS2Client(base_url="https://play.dhis2.org/2.40.0", username="admin", password="district")
        with self.assertRaises(DHIS2HTTPError):
            client.get("api/dataValueSets")

    @patch('requests.Session.request')
    def test_client_empty_response(self, mock_request):
        # Mock successful request but returning empty body
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = ""
        mock_request.return_value = mock_response
        
        client = DHIS2Client(base_url="https://play.dhis2.org/2.40.0")
        df = extract_partner_data(client, "https://play.dhis2.org/api/analytics.csv", "202601")
        self.assertTrue(df.empty)

    def test_config_loader_excel_csv(self):
        import tempfile
        import os
        from src.config.config_loader import ConfigLoader

        # Create a temp directory
        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Test Excel Mapping Loader
            excel_path = os.path.join(tmpdir, "test_mapping.xlsx")
            
            de_df = pd.DataFrame([{"Source": "src_de_1", "Dest": "dst_de_1"}])
            ou_df = pd.DataFrame([{"Source": "src_ou_1", "Dest": "dst_ou_1"}])
            
            with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
                de_df.to_excel(writer, sheet_name="data_elements", index=False)
                ou_df.to_excel(writer, sheet_name="organisation_units", index=False)
                
            loader = ConfigLoader()
            excel_mappings = loader._load_excel_mappings(excel_path)
            
            self.assertIn("src_de_1", excel_mappings["data_elements"])
            self.assertEqual(excel_mappings["data_elements"]["src_de_1"], "dst_de_1")
            self.assertIn("src_ou_1", excel_mappings["organisation_units"])
            self.assertEqual(excel_mappings["organisation_units"]["src_ou_1"], "dst_ou_1")
            
            # 2. Test CSV Mapping Loader (with type column)
            csv_path = os.path.join(tmpdir, "test_mapping.csv")
            csv_df = pd.DataFrame([
                {"type": "data_element", "source": "src_de_csv", "destination": "dst_de_csv"},
                {"type": "organisation_unit", "source": "src_ou_csv", "destination": "dst_ou_csv"}
            ])
            csv_df.to_csv(csv_path, index=False)
            
            csv_mappings = loader._load_csv_mappings(csv_path)
            
            self.assertIn("src_de_csv", csv_mappings["data_elements"])
            self.assertEqual(csv_mappings["data_elements"]["src_de_csv"], "dst_de_csv")
            self.assertIn("src_ou_csv", csv_mappings["organisation_units"])
            self.assertEqual(csv_mappings["organisation_units"]["src_ou_csv"], "dst_ou_csv")

    # 7. Partial mapping counts & partial transfer (Dry Run + Live Import)
    @patch('requests.Session.request')
    def test_partial_org_unit_mapping_counts_and_transfer(self, mock_request):
        # 2 org units total: OU_SRC_1 is mapped, OU_SRC_UNMAPPED is not mapped
        raw_data = pd.DataFrame({
            "data_element": ["DE_SRC_1", "DE_SRC_2", "DE_SRC_1"],
            "org_unit": ["OU_SRC_1", "OU_SRC_1", "OU_SRC_UNMAPPED"],
            "period": ["202601", "202601", "202601"],
            "value": [10, 20, 30]
        })
        transformed = transform_partner_data(raw_data, self.partner_config)
        report = validate_transformed_data(transformed, self.partner_config)
        summary = report.summary()

        # Verify partial mapping counts
        self.assertFalse(report.is_valid)
        self.assertTrue(report.can_partial_import)
        self.assertEqual(summary["total_ou_count"], 2)
        self.assertEqual(summary["mapped_ou_count"], 1)
        self.assertEqual(summary["missing_ou_count"], 1)
        self.assertEqual(summary["total_records"], 3)
        self.assertEqual(summary["mapped_records_count"], 2)
        self.assertEqual(summary["unmapped_records_count"], 1)

        client = DHIS2Client(base_url="https://dest.dhis2.org", username="admin", password="secret")

        # Without ignore_missing_mappings, import is blocked
        blocked = import_to_dhis2(client, transformed, self.partner_config, dry_run=True, ignore_missing_mappings=False)
        self.assertEqual(blocked["status"], "BLOCKED")

        # With ignore_missing_mappings=True, Dry Run succeeds with only the 2 mapped records
        dry = import_to_dhis2(client, transformed, self.partner_config, dry_run=True, ignore_missing_mappings=True)
        self.assertEqual(dry["status"], "DRY_RUN_SUCCESS")
        self.assertEqual(dry["records_extracted"], 3)
        self.assertEqual(dry["records_transformed"], 2)
        self.assertEqual(dry["skipped_records"], 1)
        self.assertEqual(dry["payload_preview"]["dataValuesCount"], 2)

        # Live import sends only the 2 mapped records
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "SUCCESS",
            "importCount": {"imported": 2, "updated": 0, "ignored": 0},
            "conflicts": []
        }
        mock_request.return_value = mock_response

        live = import_to_dhis2(client, transformed, self.partner_config, dry_run=False, ignore_missing_mappings=True)
        self.assertEqual(live["status"], "SUCCESS")
        self.assertEqual(live["total_records"], 2)
        self.assertEqual(live["skipped_records"], 1)
        sent_payload = mock_request.call_args.kwargs["json"]
        self.assertEqual(len(sent_payload["dataValues"]), 2)
        self.assertTrue(all(v["orgUnit"] == "OU_DST_1" for v in sent_payload["dataValues"]))

    # 8. Multiple credentials for the same server URL in ConfigLoader
    def test_multiple_credentials_same_server(self):
        import tempfile
        import os
        from src.config.config_loader import ConfigLoader

        with tempfile.TemporaryDirectory() as tmpdir:
            loader = ConfigLoader(config_dir=tmpdir) if False else None
            # Create a local_config.yaml with two credentials sharing the same base_url
            cfg_path = os.path.join(tmpdir, "local_config.yaml")
            import yaml
            cfg_data = {
                "partners": {"P1": {"name": "P1", "attribute_option_combo": "AOC1"}},
                "sources": {
                    "psi_account_a": {
                        "name": "Account A",
                        "base_url": "https://data.psi-mis.org",
                        "username": "user_a",
                        "password": "pw_a"
                    },
                    "psi_account_b": {
                        "name": "Account B",
                        "base_url": "https://data.psi-mis.org",
                        "username": "user_b",
                        "password": "pw_b"
                    }
                },
                "reports": {
                    "rep_a": {"name": "Rep A", "source_id": "psi_account_a", "pivot_table_url": "https://data.psi-mis.org/api/analytics.csv?pe={period}", "data_set": "DS1"},
                    "rep_b": {"name": "Rep B", "source_id": "psi_account_b", "pivot_table_url": "https://data.psi-mis.org/api/analytics.csv?pe={period}", "data_set": "DS2"}
                }
            }
            with open(cfg_path, "w", encoding="utf-8") as f:
                yaml.dump(cfg_data, f)

            loader = ConfigLoader(config_dir=tmpdir)
            sources = loader.get_sources()
            self.assertEqual(len(sources), 2)
            self.assertEqual(sources["psi_account_a"]["username"], "user_a")
            self.assertEqual(sources["psi_account_b"]["username"], "user_b")
            self.assertEqual(sources["psi_account_a"]["base_url"], sources["psi_account_b"]["base_url"])
            self.assertEqual(loader.get_reports()["rep_b"]["source_id"], "psi_account_b")

    # 9. Preserve District (and any extra columns) in organisation_units during load & template auto-update
    def test_organisation_units_district_column_preserved(self):
        import tempfile
        import os
        import yaml
        import src.app as app_mod
        from src.config.config_loader import ConfigLoader
        from src.validation.validator import ValidationReport

        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "local_config.yaml"), "w", encoding="utf-8") as f:
                yaml.dump({"partners": {"P1": {"name": "P1", "attribute_option_combo": "AOC1"}}, "sources": {}, "reports": {}}, f)

            mappings_dir = os.path.join(tmpdir, "mappings")
            os.makedirs(mappings_dir, exist_ok=True)
            mapping_path = os.path.join(mappings_dir, "mappings.xlsx")

            de_df = pd.DataFrame([{"Source UID": "DE_1", "Destination UID": "DDE_1", "Name": "Elem 1"}])
            ou_df = pd.DataFrame([{
                "Source UID": "OU_1",
                "Destination UID": "DOU_1",
                "Name": "Airwing Health Post",
                "District": "Lilongwe",
                "Province": "Central West Zone",
                "Country": "Malawi"
            }])
            with pd.ExcelWriter(mapping_path, engine="openpyxl") as writer:
                de_df.to_excel(writer, sheet_name="data_elements", index=False)
                ou_df.to_excel(writer, sheet_name="organisation_units", index=False)

            loader = ConfigLoader(config_dir=tmpdir)
            loaded = loader._load_excel_mappings(mapping_path)
            self.assertEqual(loaded["organisation_units"]["OU_1"], "DOU_1")

            report = ValidationReport()
            report.missing_organisation_units.add("OU_NEW_MISSING")
            state = {
                "validation_report": report,
                "partner_config": loader.get_partner_config("P1")
            }

            with patch.object(app_mod, "get_config_loader", side_effect=lambda: ConfigLoader(config_dir=tmpdir)):
                app_mod.generate_template_with_missing_keys("P1", state)

            updated_ou = pd.read_excel(mapping_path, sheet_name="organisation_units", dtype=str).fillna("")
            self.assertEqual(
                list(updated_ou.columns),
                ["Source UID", "Destination UID", "Name", "District", "Province", "Country"]
            )
            row_existing = updated_ou[updated_ou["Source UID"] == "OU_1"].iloc[0]
            self.assertEqual(row_existing["Destination UID"], "DOU_1")
            self.assertEqual(row_existing["Name"], "Airwing Health Post")
            self.assertEqual(row_existing["District"], "Lilongwe")
            self.assertEqual(row_existing["Province"], "Central West Zone")
            self.assertEqual(row_existing["Country"], "Malawi")

            row_missing = updated_ou[updated_ou["Source UID"] == "OU_NEW_MISSING"].iloc[0]
            self.assertEqual(row_missing["Destination UID"], "")
            self.assertEqual(row_missing["District"], "")

if __name__ == '__main__':
    unittest.main()
