"""Per-account ownership through HTTP: one account can never list, read,
change, delete, or detect another account's records, and every uniqueness
rule, capacity, revision, and list cursor is scoped to the account.

Two test accounts, Alice and Bob, share one database. Requests act as
whichever account self.account_id names (http_support.py's test-only
authentication). Comparing Bob's answer for Alice's real ID with his answer
for an ID that never existed shows that nothing reveals the record exists.
"""
from __future__ import annotations

import unittest

from MySolution.limits import Limits

from .db_support import add_test_account
from .http_support import ApiTestCase, etag, with_cursor

CASE = {"name": "k", "source": "1", "expected": {"kind": "value", "value": "1"}}


class TwoAccountTestCase(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.alice = self.account_id
        self.bob = add_test_account(self.store, "bob")

    def act_as(self, account_id: str) -> None:
        self.account_id = account_id

    def assertSameAsUnknown(self, method: str, path: str, real_id: str, body=None, if_match='"1"'):
        """Bob's request for Alice's record gets exactly the answer for an unknown ID."""
        unknown_id = real_id[:4] + "Z" * (len(real_id) - 4)       # same length, never issued
        answers = []
        for record_id in (real_id, unknown_id):
            arguments = (method, path.format(id=record_id)) + (() if body is None else (body,))
            response = self.api(*arguments, if_match=if_match)
            self.assertEqual(response.status_code, 404, response.json)
            answers.append((response.status_code, dict(response.headers),
                            response.data.replace(record_id.encode(), b"<id>")))
        self.assertEqual(answers[0], answers[1])


class CrossAccountRecordTests(TwoAccountTestCase):

    def setUp(self):
        super().setUp()
        self.program = self.create_program("alices program")
        self.collection = self.add_case(self.create_collection("alices tests"), "k")
        self.case_id = self.collection["cases"][0]["id"]
        self.act_as(self.bob)

    def test_program_routes_answer_not_found(self):
        program = {"name": "stolen", "source": "0"}
        self.assertSameAsUnknown("GET", "/programs/{id}", self.program["id"], if_match=None)
        self.assertSameAsUnknown("PUT", "/programs/{id}", self.program["id"], program)
        self.assertSameAsUnknown("DELETE", "/programs/{id}", self.program["id"])

    def test_collection_routes_answer_not_found(self):
        collection = {"name": "stolen"}
        self.assertSameAsUnknown("GET", "/collections/{id}", self.collection["id"], if_match=None)
        self.assertSameAsUnknown("PUT", "/collections/{id}", self.collection["id"], collection)
        self.assertSameAsUnknown("DELETE", "/collections/{id}", self.collection["id"])

    def test_nested_case_routes_answer_not_found(self):
        collection_id, case_id = self.collection["id"], self.case_id
        self.assertSameAsUnknown("POST", "/collections/{id}/cases", collection_id, CASE, if_match='"2"')
        self.assertSameAsUnknown("PUT", f"/collections/{{id}}/cases/{case_id}", collection_id, CASE,
                                 if_match='"2"')
        self.assertSameAsUnknown("DELETE", f"/collections/{{id}}/cases/{case_id}", collection_id,
                                 if_match='"2"')

    def test_alices_records_are_unchanged_afterwards(self):
        self.api("PUT", f"/programs/{self.program['id']}", {"name": "x", "source": "0"}, if_match='"1"')
        self.api("DELETE", f"/collections/{self.collection['id']}", if_match='"2"')
        self.api("DELETE", f"/collections/{self.collection['id']}/cases/{self.case_id}", if_match='"2"')
        self.act_as(self.alice)
        self.assertUnchanged(f"/programs/{self.program['id']}", self.program)
        self.assertUnchanged(f"/collections/{self.collection['id']}", self.collection)

    def test_lists_hold_only_the_accounts_own_records(self):
        self.assertEqual(self.api("GET", "/programs").json["items"], [])
        self.assertEqual(self.api("GET", "/collections").json["items"], [])
        mine = self.create_program("bobs program")
        self.assertEqual(self.api("GET", "/programs").json["items"], [mine])
        self.act_as(self.alice)
        self.assertEqual(self.api("GET", "/programs").json["items"], [self.program])


class OwnerComesOnlyFromTheServerTests(TwoAccountTestCase):

    def test_an_owner_in_the_body_or_query_is_refused(self):
        body = {"name": "p", "source": "1", "owner_id": self.bob}
        self.assertInvalid(self.api("POST", "/programs", body), "owner_id", "unknown_field")
        self.assertInvalid(self.api("POST", f"/programs?owner_id={self.bob}", {"name": "p", "source": "1"}),
                           "owner_id", "unknown_parameter")
        self.assertInvalid(self.api("GET", f"/programs?owner_id={self.bob}"), "owner_id", "unknown_parameter")
        self.assertInvalid(self.api("POST", "/collections", {"name": "c", "owner_id": self.bob}),
                           "owner_id", "unknown_field")

    def test_records_never_show_their_owner(self):
        program = self.create_program("p")
        collection = self.create_collection("c")
        for record in (program, collection):
            self.assertNotIn("owner_id", record)
            self.assertNotIn(self.alice, str(record))


class PerAccountRuleTests(TwoAccountTestCase):

    def test_names_are_unique_within_each_account_only(self):
        self.create_program("main")
        self.create_collection("smoke")
        self.assertError(self.api("POST", "/programs", {"name": "main", "source": "2"}), 409, "duplicate_name")
        self.act_as(self.bob)
        self.create_program("main")
        self.create_collection("smoke")

    def test_revisions_belong_to_each_record(self):
        alices = self.create_program("main")
        self.act_as(self.bob)
        bobs = self.create_program("main")
        response = self.api("PUT", f"/programs/{bobs['id']}", {"name": "main", "source": "3"}, if_match='"1"')
        self.assertEqual(response.headers["ETag"], etag(2))
        self.act_as(self.alice)
        self.assertUnchanged(f"/programs/{alices['id']}", alices)


class PerAccountCapacityTests(TwoAccountTestCase):

    limits = Limits(max_programs=2, max_collections=1, max_snapshots=1)

    def test_record_capacities_count_each_accounts_records_only(self):
        self.create_program("a1")
        self.create_program("a2")
        self.create_collection("ac")
        self.assertError(self.api("POST", "/programs", {"name": "a3", "source": "1"}), 409, "capacity_limit",
                         resource="programs", limit=2)
        self.act_as(self.bob)
        self.create_program("b1")
        self.create_program("b2")
        self.create_collection("bc")

    def test_snapshot_capacity_counts_each_accounts_lists_only(self):
        for name in ("a1", "a2"):
            self.create_program(name)
        self.assertIsNotNone(self.api("GET", "/programs?limit=1").json["next_cursor"])
        self.assertError(self.api("GET", "/programs?limit=1"), 409, "capacity_limit",
                         resource="list_snapshots", limit=1)
        self.act_as(self.bob)
        for name in ("b1", "b2"):
            self.create_program(name)
        self.assertIsNotNone(self.api("GET", "/programs?limit=1").json["next_cursor"])


class CursorOwnershipTests(TwoAccountTestCase):

    def test_another_account_cannot_replay_a_cursor(self):
        for name in ("a1", "a2", "a3"):
            self.create_program(name)
        cursor = self.api("GET", "/programs?limit=1").json["next_cursor"]
        self.act_as(self.bob)
        replayed = self.api("GET", with_cursor("/programs", cursor))
        forged = self.api("GET", with_cursor("/programs", "A" * 22 + ".1"))
        self.assertInvalid(replayed, "cursor", "unknown_cursor")
        self.assertEqual(replayed.json, forged.json)
        # The snapshot is still Alice's to read.
        self.act_as(self.alice)
        self.assertEqual([p["name"] for p in self.api("GET", with_cursor("/programs", cursor)).json["items"]],
                         ["a2", "a3"])


if __name__ == "__main__":
    unittest.main()
