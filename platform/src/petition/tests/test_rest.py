import logging
import re
from contextlib import ExitStack
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from expunger.tests.test_rest import Authenticated
from petition import factories
from expunger.factories import OrganizationFactory, AttorneyFactory

from docket_parser import test_data_path

# Stands in for client PII in tests that assert it never reaches a response or log.
SECRET = "CLIENT-SECRET-4f9a1c"


class TestPetitionAPI(Authenticated, TestCase):
    """Check that the petition generating REST API works"""

    def petition_fields(self):
        """Produce the petition fields expected by the backend."""
        petitioner = factories.PetitionerFactory()
        docket = factories.DocketIdFactory()
        petition = factories.PetitionFactory()
        fines = factories.FinesFactory()
        charges = [factories.ChargeFactory(), factories.ChargeFactory()]
        organization = OrganizationFactory()
        attorney = AttorneyFactory()

        return {
            "petitioner": {
                "name": petitioner.name,
                "aliases": petitioner.aliases,
                "dob": petitioner.dob.isoformat(),
                "ssn": petitioner.ssn,
                "address": {
                    "street1": petitioner.address.street1,
                    "street2": petitioner.address.street2,
                    "city": petitioner.address.city,
                    "state": petitioner.address.state,
                    "zipcode": petitioner.address.zipcode
                }
            },
            "petition": {
                "date": petition.date,
                "complaint_date": petition.complaint_date,
                "arrest_date": petition.arrest_date,
                "ratio": petition.ratio.name,
                "otn": petition.otn,
                "judge": petition.judge,
            },
            "dockets": [str(docket)],
            "fines": {
                "total": fines.total,
                "paid": fines.paid
            },
            "charges": [
                {
                "date": charges[0].date,
                "statutes": charges[0].statute,
                "grade": charges[0].grade,
                "description": charges[0].description,
                "disposition": charges[0].disposition,
                },
                {
                "date": charges[1].date,
                "statutes": charges[1].statute,
                "grade": charges[1].grade,
                "description": charges[1].description,
                "disposition": charges[1].disposition,
                }
            ],
            "category": "Docket",
            "organization": {
                "name": organization.name,
                "address": {
                    "pk": 1,
                    "street1": organization.address.street1,
                    "street2": organization.address.street2,
                    "city": organization.address.city,
                    "state": organization.address.state,
                    "zipcode": organization.address.zipcode
                },
                "phone": organization.phone,
                "pk": 1,
                "url": "http://localhost:8000/api/v0.2.0/expunger/organization/1",
            },
            "attorney": {
                "name": f"{attorney.user.first_name} {attorney.user.last_name}",
                "bar": attorney.bar,
                "pk": attorney.pk,
                "url": f"http://localhost:8000/api/v0.2.0/expunger/attorney/{attorney.pk}/",
                "user_id": attorney.user_id,
            },
        }

    def test_petition(self):
        """Petitions can be produced via REST"""

        data = self.petition_fields()

        url = reverse("petition:generate")
        res = self.authenticated_client.post(url, data, content_type="application/json")
        self.assertEqual(res.status_code, 200)

    def test_missing_field_returns_detail_only_400(self):
        """A typed error raised in the view reaches the client as `{"detail": ...}`.

        Request-level counterpart of `test_errors.py`'s
        `test_recognized_exception_is_returned_not_swallowed`.
        PR #84 manual test: "Missing required generation field" (`fines`).
        Every required top-level key goes through the same `except KeyError`.
        """
        for key in ("petitioner", "petition", "fines", "organization", "attorney"):
            with self.subTest(missing=key):
                data = self.petition_fields()
                del data[key]

                res = self.authenticated_client.post(
                    reverse("petition:generate"), data, content_type="application/json"
                )

                self.assertEqual(res.status_code, 400)
                self.assertEqual(set(res.json()), {"detail"})
                # "key." with the period: "petition" alone is a substring of "petitioner".
                self.assertIn(f"{key}.", res.json()["detail"])

    def test_missing_nested_field_returns_detail_only_400(self):
        """A key missing inside a nested object is reported the same way.

        This is what a fresh dev environment hit before `seed_dev_data`: no
        profile, so `organization.address` was `{}` and `Organization.from_dict`
        raised `KeyError("pk")`.
        """
        data = self.petition_fields()
        del data["organization"]["address"]["pk"]

        res = self.authenticated_client.post(
            reverse("petition:generate"), data, content_type="application/json"
        )

        self.assertEqual(res.status_code, 400)
        self.assertEqual(set(res.json()), {"detail"})
        self.assertIn("pk", res.json()["detail"])

    def test_unhandled_exception_returns_generic_json_500(self):
        """An exception DRF doesn't recognize becomes a generic JSON 500, and is logged.

        Request-level counterpart of `test_errors.py`'s
        `test_unhandled_exception_returns_json_500` (the handler's `None`
        branch) and `test_unhandled_exception_logs_the_traceback`.
        PR #84 manual test: "Unexpected generation failure".

        A null `organization.address` makes `Organization.from_dict` evaluate
        `None["pk"]`, a TypeError rather than a KeyError, so no view `except`
        catches it.
        """
        data = self.petition_fields()
        data["organization"]["address"] = None

        with self.assertLogs("django", level="ERROR") as logs:
            res = self.authenticated_client.post(
                reverse("petition:generate"), data, content_type="application/json"
            )

        self.assertEqual(res.status_code, 500)
        self.assertEqual(
            res.json(), {"detail": "Something went wrong on our end. Please try again."}
        )
        self.assertTrue(
            any(r.exc_info and r.exc_info[0] is TypeError for r in logs.records)
        )


class TestGeneratorReportAPI(Authenticated, TestCase):
    """Check that the generator report REST API works"""

    def test_generator_report(self):
        """Generator report can be produced via REST API"""
        
        data = {
            "name": "Jon Doe",
            "dob": "1900-10-22",
            "actions": {
                "partial": 1,
                "full": 1,
            },
            "petitionSummaries": [
                {
                    "docket_numbers": ['CP-451-CR-4896578-1000', 'CP-51-MD-7321720-7237'],
                    "otn": "D 321123-5",
                    "action": "partial",
                    "error": False,
                },
                {
                    "docket_numbers": ['CP-51-CR-1562453-2000'],
                    "otn": "L 741258-3",
                    "action": "full",
                    "error": False,
                },
            ],
        }

        url = reverse("petition:generator-report")
        res = self.authenticated_client.post(url, data, content_type="application/json")
        self.assertEqual(res.status_code, 200)

    def test_missing_name_returns_400(self):
        """The other view that raises `MissingField` also returns a detail-only 400."""
        res = self.authenticated_client.post(
            reverse("petition:generator-report"), {}, content_type="application/json"
        )

        self.assertEqual(res.status_code, 400)
        self.assertEqual(set(res.json()), {"detail"})
        self.assertIn("name", res.json()["detail"])


class TestDocketParserAPI(Authenticated, TestCase):
    """Tests for the REST docket processing API"""

    def test_post_docket(self):
        """Check that posting a specific docket file works and generates expected information."""
        url = reverse("petition:parse-docket")

        pdf_path = test_data_path / "dockets" / "pdfs" / "anon_merge-cp-01.pdf"

        with pdf_path.open("rb") as file:
            res = self.authenticated_client.post(url, {"docket_file": file})
        self.assertEqual(res.status_code, 200)
        # I spent an hour looking for documentation of the .json method of Response, or its definition in source code,
        # and couldn't find anything. Can't tell if it comes from rest_framework or base django.
        # I did find some usages of it without explanation in django-rest-framework tests/test_requests_client.py
        jsr = res.json()

        # Not storing sensitive PII in tests, instead checking that result has correct shape
        petitioner = jsr["petitioner"]
        assert len(petitioner["name"]) == 14
        assert len(petitioner["aliases"]) == 1
        assert len(petitioner["aliases"][0]) == 12
        dob = petitioner["dob"]
        assert re.match(r"^\d{4}-\d{2}-\d{2}$", dob), f"Incorrect or missing date of birth: {dob}"

        self.assertEqual(
            jsr["petitions"][0]["docket_info"],
            {
                "judge": "Fleisher, Leslie",
                "complaint_date": "1913-11-16",
                "arrest_date": "1902-04-11",
                "otn": "T 760873-7",
                "ratio": "full",
            }
        )

        self.assertEqual(
            jsr["petitions"][0]["docket_numbers"],
            ["CP-51-CR-8442151-4164", "MC-51-CR-2011455-6885"]
        )

        self.assertEqual(
            jsr["petitions"][0]["charges"],
            [
                {
                    "description": "FORGERY",
                    "statute": "18 § 4101",
                    "date": "1917-02-28",
                    "grade": None,
                    "disposition": "Nolle Prossed"
                },
                {
                    "description": "THEFT BY UNLAWFUL TAKING OR DISPOSITION",
                    "statute": "18 § 3921",
                    "date": "1917-02-28",
                    "grade": None,
                    "disposition": "Nolle Prossed"
                },
                {
                    "description": "THEFT BY DECEPTION",
                    "statute": "18 § 3922",
                    "date": "1917-02-28",
                    "grade": None,
                    "disposition": "Nolle Prossed"
                },
                {
                    "description": "THEFT BY RECEIVING STOLEN PROPERTY",
                    "statute": "18 § 3925",
                    "date": "1917-02-28",
                    "grade": None,
                    "disposition": "Nolle Prossed"
                },
                {
                    "description": "TAMPERING WITH RECORDS OR IDENTIFICATION",
                    "statute": "18 § 4104",
                    "date": "1917-02-28",
                    "grade": None,
                    "disposition": "Nolle Prossed"
                },
                {
                    "description": "Bad Checks",
                    "statute": "18 § 4105 §§ A1",
                    "date": "1917-02-28",
                    "grade": "M2",
                    "disposition": "Guilty Plea"
                },
                {
                    "description": "SECURING EXEC DOCUMENTS BY DECEPTION",
                    "statute": "18 § 4114",
                    "date": "1917-02-28",
                    "grade": None,
                    "disposition": "Nolle Prossed"
                }
            ]
        )

    def test_post_fines(self):
        """Get amounts for fines & fees."""
        url = reverse("petition:parse-docket")
        pdf_path = test_data_path / "dockets" / "pdfs" / "anon_merge-cp-01.pdf"

        with pdf_path.open("rb") as f:
            res = self.authenticated_client.post(url, {"docket_file": f})

        self.assertEqual(res.status_code, 200)
        jsr = res.json()

        self.assertEqual(
            jsr["petitions"][0]["fines"],
            {
                "total": 7842.12,
                "paid": 1196.0 + 1519.48
            }
        )

    def test_post_court_summary(self):
        """Check that posting a specific court summary file works and generates
        expected information"""
        url = reverse("petition:parse-docket")

        pdf_path = test_data_path / "court_summaries" / "pdfs" / "anon_publicly-available.pdf"
        with pdf_path.open("rb") as file:
            res = self.authenticated_client.post(url, {"docket_file": file})
        self.assertEqual(res.status_code, 200)
        jsr = res.json()

        petitioner = jsr["petitioner"]
        assert len(petitioner["name"]) == 12
        assert len(petitioner["aliases"]) == 3
        assert len(petitioner["aliases"][0]) == 19
        dob = petitioner["dob"]
        assert re.match(r"^\d{4}-\d{2}-\d{2}$", dob), f"Incorrect or missing date of birth: {dob}"

        assert len(jsr["petitions"]) == 2

        self.assertEqual(
            jsr["petitions"][0]["docket_info"],
            {
                "arrest_date": "1912-01-11",
                "complaint_date": None,
                "judge": "Hayden, Charles",
                "otn": "P 975786-5",
                "ratio": "full"
            }
        )

        self.assertEqual(
            jsr["petitions"][0]["docket_numbers"],
            ["CP-51-CR-1335055-0346", "MC-51-CR-6340310-2635"]
        )

        self.assertEqual(
            jsr["petitions"][0]["charges"],
            [
                {
                    "description": "Robbery-Inflict Threat Imm Bod Inj",
                    "statute": "18 § 3701",
                    "date": None,
                    "grade": None,
                    "disposition": None
                },
                {
                    "description": "Criminal Attempt - Theft By Unlaw Taking-Movable Prop",
                    "statute": "18 § 901",
                    "date": None,
                    "grade": None,
                    "disposition": None
                },
                {
                    "description": "Criminal Mischief - Damage Property",
                    "statute": "18 § 3304",
                    "date": None,
                    "grade": None,
                    "disposition": None
                },
                {
                    "description": "Robbery-Inflict Threat Imm Bod Inj",
                    "statute": "18 § 3701 §§ A1IV",
                    "date": "1940-09-27",
                    "grade": "F2",
                    "disposition": "Held for Court"
                },
                {
                    "description": "Criminal Attempt - Theft By Unlaw Taking-Movable Prop",
                    "statute": "18 § 901 §§ A",
                    "date": "1940-09-27",
                    "grade": "M1",
                    "disposition": "Held for Court"
                },
                {
                    "description": "Criminal Mischief - Damage Property",
                    "statute": "18 § 3304 §§ A5",
                    "date": "1940-09-27",
                    "grade": "M2",
                    "disposition": "Held for Court"
                }
            ]
        )

        self.assertEqual(
            jsr["petitions"][1]["docket_numbers"],
            ["MC-51-CR-0515540-5251"]
        )

    @pytest.mark.slow
    def test_all_dockets(self):
        """Check that each test docket can be processed without error. (Does not check for correct result)"""
        url = reverse("petition:parse-docket")
        test_docket_paths = (test_data_path / "dockets" / "pdfs").glob("*.pdf")
        for test_docket_path in test_docket_paths:
            with test_docket_path.open("rb") as f:
                response = self.authenticated_client.post(url, {"docket_file": f})
                assert response.status_code == 200
                expected_keys = {"petitioner", "petitions"}
                assert set(response.json().keys()) == expected_keys
                expected_petition_keys = {"charges", "docket_info", "docket_numbers", "fines", "category"}
                assert set(response.json()["petitions"][0].keys()) == expected_petition_keys

    def test_multidockets_1(self):
        """Ensure we get relevant docket numbers from anon_merge-cp-01.pdf"""
        expect = ["CP-51-CR-8442151-4164", "MC-51-CR-2011455-6885"]

        pdf_path = test_data_path / "dockets" / "pdfs" / "anon_merge-cp-01.pdf"
        url = reverse("petition:parse-docket")

        with pdf_path.open("rb") as f:
            res = self.authenticated_client.post(url, {"docket_file": f})

        jsr = res.json()

        self.assertEqual(res.status_code, 200)
        self.assertNotIn("error", jsr, msg=f"Unexpected error: {jsr}")
        self.assertEqual(jsr["petitions"][0]["docket_numbers"], expect)

    def test_multidockets_2(self):
        """Ensure we get relevant docket numbers from anon_merge-mc-02.pdf"""
        expect = ["MC-51-CR-5319217-9189", "CP-51-CR-6693526-3219"]

        pdf_path = test_data_path / "dockets" / "pdfs" / "anon_merge-mc-02.pdf"
        url = reverse("petition:parse-docket")

        with pdf_path.open("rb") as f:
            res = self.authenticated_client.post(url, {"docket_file": f})

        jsr = res.json()

        self.assertEqual(res.status_code, 200)
        self.assertNotIn("error", jsr, msg=f"Unexpected error: {jsr}")
        self.assertEqual(jsr["petitions"][0]["docket_numbers"], expect)

    def test_all_court_summaries(self):
        """Check that each test court summary can be processed without error.
        (Does not check for correct result)"""
        url = reverse("petition:parse-docket")
        test_court_summary_paths = (test_data_path / "court_summaries" / "pdfs").glob("*.pdf")
        for test_court_summary_path in test_court_summary_paths:
            with test_court_summary_path.open("rb") as f:
                response = self.authenticated_client.post(url, {"docket_file": f})
                assert response.status_code == 200
                expected_keys = {"petitioner", "petitions"}
                assert set(response.json().keys()) == expected_keys
                expected_petition_keys = {"charges", "docket_info", "docket_numbers", "fines", "category", "county"}
                assert set(response.json()["petitions"][0].keys()) == expected_petition_keys

    def test_docket_grouping(self):
        """Check that records from a court summary and court dockets are correctly grouped by OTN and docket number"""
        url = reverse("petition:parse-docket")
        pdf_paths = (test_data_path / "combined_records" / "pdfs").glob("anon_example_01*.pdf")
        with ExitStack() as stack:
            files = {"docket_file": [stack.enter_context(open(path, "rb")) for path in pdf_paths]}
            res = self.authenticated_client.post(url, files)
        jsr = res.json()

        # We want the OTNs in the order that they appear on the Court Summary
        OTNs = [petition["docket_info"].get("otn") for petition in jsr["petitions"]]
        assert OTNs == ["F 372272-1", "P 733709-9", "N 665222-2", "W 900260-2"]

        # Order of docket numbers within each petition doesn't matter, so we use sets
        docket_number_sets = [set(petition.get("docket_numbers")) for petition in jsr["petitions"]]
        expected_docket_number_sets = [{"CP-51-CR-3598712-5872", "MC-51-CR-5827715-5723"},
                                       {"MC-51-CR-2358911-1585"},
                                       {"MC-51-CR-5587585-2178"},
                                       {"CP-51-CR-2587279-1518", "MC-51-CR-5899178-1791"}]
        assert docket_number_sets == expected_docket_number_sets
        assert len(jsr["petitions"]) == 4

    def test_no_files_returns_400(self):
        """An upload with no `docket_file` is rejected.

        PR #84 manual test: "Empty upload" (the curl half -- the UI blocks this
        before sending, so only the endpoint can be exercised this way).
        """
        res = self.authenticated_client.post(reverse("petition:parse-docket"), {})

        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json(), {"detail": "No files were uploaded."})

    def test_unreadable_pdf_returns_422_without_leaking_contents(self):
        """A file that can't be parsed gets a 422 that names it and nothing else.

        PR #84 manual test: "Unreadable PDF". Also the PII regression test
        tracked in `test_errors.py`: the parser's exception text, which can
        quote the uploaded document, must not reach the response. The parser
        is patched to raise with `SECRET` in its message so the assertion
        can't pass just because the real parser never echoes it.
        """
        bad_file = SimpleUploadedFile("not-a-pa-docket.pdf", b"deliberately not a PDF")

        with mock.patch("petition.views.docket_parser.parse_pdf", side_effect=ValueError(SECRET)), \
                self.assertLogs("django", level="ERROR"):
            res = self.authenticated_client.post(
                reverse("petition:parse-docket"), {"docket_file": bad_file}
            )

        self.assertEqual(res.status_code, 422)
        detail = res.json()["detail"]
        self.assertIn("not-a-pa-docket.pdf", detail)
        self.assertNotIn(SECRET, res.content.decode())

    def test_malformed_petitioner_json_returns_400_and_logs_position(self):
        """Undecodable `petitioner` JSON is rejected, and the log has no payload.

        The log carries the byte length and error position only; the blob is
        the petitioner's PII.
        """
        # The petitioner JSON is decoded before any file is parsed, so the
        # file's contents don't matter.
        file = SimpleUploadedFile("x.pdf", b"x")

        with self.assertLogs("django", level="WARNING") as logs:
            res = self.authenticated_client.post(
                reverse("petition:parse-docket"),
                {"docket_file": file, "petitioner": f'{{"name": "{SECRET}"'},
            )

        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            res.json(),
            {"detail": "The petitioner information sent with the upload wasn't valid."},
        )
        logged = "\n".join(logs.output)
        self.assertIn("error at position", logged)
        self.assertNotIn(SECRET, logged)
