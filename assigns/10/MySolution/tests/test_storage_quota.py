"""The per-account storage quota (API.md section 4): how saved text is
measured, and what happens at the limit.

The quota counts the UTF-8 bytes of every name, description, source, and
expected value the account has saved. Tests use a small quota so the boundary
can be reached with a few short records; the default is checked on its own.
"""
from __future__ import annotations

import unittest

from MySolution.limits import Limits
from MySolution.models import collection_bytes, program_bytes, text_bytes
from MySolution.service import StudioService

from .db_support import add_test_account
from .http_support import ApiTestCase, etag
from .unit_support import ServiceTestCase, case_input, collection_input, if_match, page, program_input


class MeasuringTests(ServiceTestCase):
    """store.storage_bytes agrees with the sizes models.py computes, byte for byte."""

    def used(self, owner_id: str | None = None) -> int:
        with self.store.transaction():
            return self.store.storage_bytes(owner_id or self.owner)

    def test_an_account_with_nothing_saved_uses_nothing(self):
        self.assertEqual(self.used(), 0)

    def test_a_small_program_is_counted_exactly(self):
        # "é" is 2 bytes, "λ→x" is 2 + 3 + 1, and "note" is 4: 12 in all.
        self.service.create_program(program_input("é", "λ→x", description="note"))
        self.assertEqual(text_bytes("é", "λ→x", "note"), 12)
        self.assertEqual(self.used(), 12)

    def test_text_is_measured_in_utf8_bytes_whatever_the_characters(self):
        samples = {"ascii": "plain", "two bytes": "éßñ", "three bytes": "日本語→λ", "four bytes": "𝔘🙂😀",
                   "combining": "éä", "control": "tab\tnewline\nnul\x00"}
        expected = 0
        for name, text in samples.items():
            program = self.service.create_program(program_input(name, text, description=text))
            self.assertEqual(program_bytes(program), len(name.encode()) + 2 * len(text.encode("utf-8")))
            expected += program_bytes(program)
        self.assertEqual(self.used(), expected)

    def test_collections_and_every_field_of_their_cases_are_counted(self):
        collection = self.service.create_collection(collection_input("tests", description="d€"))
        collection = self.service.add_case(collection.id, if_match(1), case_input(
            "value ✓", "6 * 7", {"kind": "value", "value": "42 ✓"}, description="säv"))
        collection = self.service.add_case(collection.id, if_match(2), case_input(
            "type", "1 + true", {"kind": "error", "category": "type"}))
        by_hand = (text_bytes("tests", "d€")
                   + text_bytes("value ✓", "6 * 7", "42 ✓", "säv")
                   + text_bytes("type", "1 + true"))          # an expected error has no saved text
        self.assertEqual(collection_bytes(collection), by_hand)
        self.assertEqual(self.used(), by_hand)

    def test_it_follows_every_change(self):
        program = self.service.create_program(program_input("p", "x" * 100))
        self.assertEqual(self.used(), 101)
        self.service.replace_program(program.id, if_match(1), program_input("p", "x" * 40, description="dd"))
        self.assertEqual(self.used(), 43)
        collection = self.service.create_collection(collection_input("c"))
        collection = self.service.add_case(collection.id, if_match(1), case_input("k", "1", {"kind": "value", "value": "1"}))
        self.assertEqual(self.used(), 43 + 1 + 3)
        self.service.delete_case(collection.id, collection.cases[0].id, if_match(2))
        self.assertEqual(self.used(), 43 + 1)
        self.service.delete_program(program.id, if_match(2))
        self.assertEqual(self.used(), 1)
        self.service.add_case(collection.id, if_match(3), case_input("k", "12345", {"kind": "value", "value": "1"}))
        self.service.delete_collection(collection.id, if_match(4))       # its cases go with it
        self.assertEqual(self.used(), 0)

    def test_each_account_is_measured_alone(self):
        bob = add_test_account(self.store, "bob")
        sizes = {}
        for owner, program, collection, case in ((self.owner, 50, 20, 300), (bob, 7, 3, 11)):
            library = self.service_for(owner)
            library.create_program(program_input("p", "x" * program))                          # 1 + program
            made = library.create_collection(collection_input("c", description="d" * collection))   # 1 + collection
            library.add_case(made.id, if_match(1), case_input("k", "s" * case, {"kind": "value", "value": "vv"}))
            sizes[owner] = (1 + program) + (1 + collection) + (1 + case + 2)
        self.assertEqual(sizes, {self.owner: 375, bob: 26})
        self.assertEqual((self.used(), self.used(bob)), (375, 26))
        self.assertEqual(self.used("usr_nobody"), 0)


class QuotaTests(ServiceTestCase):

    limits = Limits(max_storage_bytes=1000)

    def used(self) -> int:
        with self.store.transaction():
            return self.store.storage_bytes(self.owner)

    def assertOverQuota(self, call, *args) -> None:
        before = self.used()
        error = self.assertApiError("capacity_limit", call, *args, resource="storage", limit=1000)
        self.assertEqual(self.used(), before)                 # a refused change stores nothing
        return error

    def test_the_quota_can_be_reached_exactly_and_not_passed_by_one_byte(self):
        program = self.service.create_program(program_input("p", "x" * 999))          # 1 + 999 = 1000
        self.assertEqual(self.used(), 1000)
        error = self.assertOverQuota(self.service.replace_program, program.id, if_match(1),
                                     program_input("p", "x" * 1000))
        self.assertEqual(error.message, "An account holds at most 1000 bytes of saved text. This account "
                                        "holds 1000, and this change would add 1. Delete or shorten something first.")
        self.assertOverQuota(self.service.create_program, program_input("q", "1"))
        self.assertOverQuota(self.service.create_collection, collection_input("c"))
        stored = self.service.get_program(program.id)
        self.assertEqual((stored.revision, len(stored.source)), (1, 999))

    def test_one_byte_under_the_quota_leaves_room_for_exactly_one_byte(self):
        program = self.service.create_program(program_input("p", "x" * 998))          # 999 used
        self.assertOverQuota(self.service.replace_program, program.id, if_match(1), program_input("p", "x" * 1000))
        self.service.replace_program(program.id, if_match(1), program_input("p", "x" * 999))
        self.assertEqual(self.used(), 1000)

    def test_bytes_are_counted_not_characters(self):
        # 334 three-byte characters are 1002 bytes: 334 characters would fit, 1002 bytes do not.
        self.assertOverQuota(self.service.create_program, program_input("p", "→" * 334))
        self.service.create_program(program_input("p", "→" * 333))                    # 1 + 999
        self.assertEqual(self.used(), 1000)

    def test_every_kind_of_saved_text_counts_toward_it(self):
        collection = self.service.create_collection(collection_input("c", description="d" * 689))   # 690
        collection = self.service.add_case(collection.id, if_match(1), case_input(
            "k", "s" * 100, {"kind": "value", "value": "v" * 100}, description="e" * 99))            # 300 more
        self.assertEqual(self.used(), 990)                    # room for 10 more bytes
        case_id = collection.cases[0].id

        def case(name="k", source="s" * 100, value="v" * 100, description="e" * 99):
            return case_input(name, source, {"kind": "value", "value": value}, description=description)

        eleven_more = {"name": case(name="k" * 12), "source": case(source="s" * 111),
                       "expected value": case(value="v" * 111), "description": case(description="e" * 110)}
        for field, fields in eleven_more.items():
            with self.subTest(eleven_bytes_more_in_the_cases=field):
                self.assertOverQuota(self.service.replace_case, collection.id, case_id, if_match(2), fields)
        self.assertOverQuota(self.service.add_case, collection.id, if_match(2), case_input("k2", "s" * 8))   # 2 + 8 + 2
        self.assertOverQuota(self.service.replace_collection, collection.id, if_match(2),
                             collection_input("c" * 12, description="d" * 689))
        self.assertOverQuota(self.service.replace_collection, collection.id, if_match(2),
                             collection_input("c", description="d" * 700))
        self.assertOverQuota(self.service.create_program, program_input("p", "x" * 9, description="y"))
        self.assertEqual(self.service.get_collection(collection.id), collection)
        # Ten more bytes in any one field fit exactly.
        ten_more = {"name": case(name="k" * 11), "source": case(source="s" * 110),
                    "expected value": case(value="v" * 110), "description": case(description="e" * 109)}
        for revision, (field, fields) in enumerate(ten_more.items(), 2):
            with self.subTest(ten_bytes_more_in_the_cases=field):
                self.service.replace_case(collection.id, case_id, if_match(revision), fields)
                self.assertEqual(self.used(), 1000)

    def test_changes_that_add_nothing_always_pass(self):
        program = self.service.create_program(program_input("p", "x" * 499))                 # 500
        collection = self.service.create_collection(collection_input("c", description="d" * 99))   # 100
        collection = self.service.add_case(collection.id, if_match(1), case_input(
            "k", "s" * 397, {"kind": "value", "value": "vv"}))                                # 400
        self.assertEqual(self.used(), 1000)
        # Same size: other text, another name of the same length.
        self.service.replace_program(program.id, if_match(1), program_input("q", "y" * 499))
        self.service.replace_case(collection.id, collection.cases[0].id, if_match(2),
                                  case_input("j", "t" * 397, {"kind": "error", "category": "type"}, description="ww"))
        self.assertEqual(self.used(), 1000)
        # Smaller.
        self.service.replace_collection(collection.id, if_match(3), collection_input("c"))
        self.service.replace_program(program.id, if_match(2), program_input("q", "y"))
        self.assertEqual(self.used(), 1000 - 99 - 498)
        # Deleting, and then using the room that freed.
        self.service.delete_program(program.id, if_match(3))
        self.service.create_program(program_input("r", "z" * 598))
        self.assertEqual(self.used(), 1000)

    def test_an_account_already_over_a_lowered_quota_can_shrink_and_delete_but_not_grow(self):
        program = self.service.create_program(program_input("p", "x" * 899))                 # 900
        other = self.service.create_program(program_input("o", "y" * 49))                    # 950
        lowered = StudioService(self.store, Limits(max_storage_bytes=100), owner_id=self.owner,
                                snapshots=self.snapshots)
        self.assertApiError("capacity_limit", lowered.replace_program, program.id, if_match(1),
                            program_input("p", "x" * 900), resource="storage", limit=100)
        self.assertApiError("capacity_limit", lowered.create_program, program_input("n", "1"),
                            resource="storage", limit=100)
        lowered.replace_program(program.id, if_match(1), program_input("q", "z" * 899))       # same size: allowed
        lowered.replace_program(program.id, if_match(2), program_input("p", "x" * 500))       # still over, but smaller
        lowered.delete_program(other.id, if_match(1))
        self.assertEqual(self.used(), 501)
        self.assertEqual([p.name for p in lowered.list_programs(page(10)).items], ["p"])

    def test_each_account_has_its_own_quota(self):
        # Alice fills her quota with a program, a collection, and a case.
        self.service.create_program(program_input("p", "x" * 399))                              # 400
        collection = self.service.create_collection(collection_input("c", description="d" * 99))    # 100
        self.service.add_case(collection.id, if_match(1), case_input("k", "s" * 497, {"kind": "value", "value": "vv"}))
        self.assertEqual(self.used(), 1000)
        # None of it counts against Bob, who can fill his own in the same three ways.
        bob = self.service_for(add_test_account(self.store, "bob"))
        bob.create_program(program_input("p", "y" * 399))
        bobs = bob.create_collection(collection_input("c", description="d" * 99))
        bob.add_case(bobs.id, if_match(1), case_input("k", "s" * 497, {"kind": "value", "value": "vv"}))
        self.assertApiError("capacity_limit", bob.create_program, program_input("q", "1"), resource="storage")
        self.assertOverQuota(self.service.create_program, program_input("q", "1"))

    def test_earlier_checks_still_come_first(self):
        program = self.service.create_program(program_input("p", "x" * 999))
        too_big = program_input("p", "x" * 5000)
        self.assertApiError("record_not_found", self.service.replace_program, "prg_missing", if_match(1), too_big)
        self.assertApiError("revision_conflict", self.service.replace_program, program.id, if_match(7), too_big)
        self.service.replace_program(program.id, if_match(1), program_input("p", "x"))
        self.service.create_program(program_input("taken", "1"))
        self.assertApiError("duplicate_name", self.service.create_program, program_input("taken", "x" * 5000))


class QuotaThroughHttpTests(ApiTestCase):

    limits = Limits(max_storage_bytes=2000)

    def test_the_default_quota_is_ten_mebibytes(self):
        self.assertEqual(Limits().max_storage_bytes, 10 * 1024 * 1024)
        self.assertEqual(Limits().max_storage_bytes, 10_485_760)

    def test_a_change_past_the_quota_is_409_and_changes_nothing(self):
        program = self.create_program("p", source="x" * 1500)
        response = self.api("POST", "/programs", {"name": "q", "source": "y" * 500})
        error = self.assertError(response, 409, "capacity_limit", resource="storage", limit=2000)
        self.assertIn("at most 2000 bytes of saved text", error["message"])
        grow = self.api("PUT", f"/programs/{program['id']}", {"name": "p", "source": "x" * 2000}, if_match=etag(1))
        self.assertError(grow, 409, "capacity_limit", resource="storage", limit=2000)
        self.assertUnchanged(f"/programs/{program['id']}", program)
        self.assertEqual(self.api("GET", "/programs").json["items"], [program])

    def test_cases_are_refused_the_same_way_and_the_collection_keeps_its_revision(self):
        collection = self.add_case(self.create_collection("c"), "k", source="s" * 1500)
        response = self.api("POST", f"/collections/{collection['id']}/cases",
                            {"name": "k2", "source": "s" * 600, "expected": {"kind": "value", "value": "1"}},
                            if_match=etag(2))
        self.assertError(response, 409, "capacity_limit", resource="storage", limit=2000)
        self.assertUnchanged(f"/collections/{collection['id']}", collection)

    def test_the_other_account_is_not_affected(self):
        self.create_program("p", source="x" * 1900)
        self.assertError(self.api("POST", "/programs", {"name": "q", "source": "y" * 200}), 409, "capacity_limit")
        self.account_id = add_test_account(self.store, "bob")
        self.create_program("q", source="y" * 1900)

    def test_deleting_makes_room(self):
        program = self.create_program("p", source="x" * 1900)
        self.assertError(self.api("POST", "/programs", {"name": "q", "source": "y" * 200}), 409, "capacity_limit")
        self.assertEqual(self.api("DELETE", f"/programs/{program['id']}", if_match=etag(1)).status_code, 204)
        self.create_program("q", source="y" * 1900)


if __name__ == "__main__":
    unittest.main()
