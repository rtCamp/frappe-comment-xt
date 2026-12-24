"""Visibility-mode coverage of filter_comments_by_visibility plus the timeline integration path through add_comments_in_timeline."""

from unittest.mock import patch as mock_patch

import frappe
from frappe.tests import IntegrationTestCase

from frappe_comment_xt.helpers import comment as helper
from frappe_comment_xt.helpers.comment import (
    add_comments_in_timeline,
    filter_comments_by_visibility,
    get_thread_participants,
)
from frappe_comment_xt.tests import (
    TEST_TAG,
    TEST_USER,
    TEST_USER_2,
    TEST_USER_3,
    as_user,
    make_test_comment,
    make_test_tag,
    make_test_user,
)


def _fetch(names):
    """Return the {name, owner, custom_visibility} shape that filter_comments_by_visibility consumes."""
    return frappe.get_all(
        "Comment",
        filters={"name": ["in", names]},
        fields=["name", "owner", "custom_visibility"],
    )


class TestFilterCommentsByVisibility(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        make_test_user(TEST_USER)
        make_test_user(TEST_USER_2)
        make_test_user(TEST_USER_3)
        make_test_tag()

    def test_null_visibility_is_treated_as_everyone(self):
        """A comment with NULL custom_visibility (legacy pre-install rows) is visible to non-owners."""
        raw = frappe.get_doc(
            {
                "doctype": "Comment",
                "comment_type": "Comment",
                "reference_doctype": "Tag",
                "reference_name": TEST_TAG,
                "comment_email": TEST_USER,
                "comment_by": TEST_USER,
                "content": "legacy comment",
            }
        ).insert(ignore_permissions=True)
        # The Custom Field's default ("Visible to everyone") fires on insert; force NULL to simulate a pre-install row.
        frappe.db.set_value("Comment", raw.name, "custom_visibility", None, update_modified=False)

        result = filter_comments_by_visibility(_fetch([raw.name]), TEST_USER_2)
        self.assertEqual([c.name for c in result], [raw.name])

    def test_visible_to_only_you_hidden_from_non_owner(self):
        """Non-owner cannot see a private comment."""
        private = make_test_comment(owner=TEST_USER, custom_visibility="Visible to only you")
        self.assertEqual(filter_comments_by_visibility(_fetch([private.name]), TEST_USER_2), [])

    def test_visible_to_only_you_visible_to_owner(self):
        """Owner can see their own private comment."""
        private = make_test_comment(owner=TEST_USER, custom_visibility="Visible to only you")
        result = filter_comments_by_visibility(_fetch([private.name]), TEST_USER)
        self.assertEqual([c.name for c in result], [private.name])

    def test_visible_to_mentioned_visible_to_owner(self):
        """Owner of a 'Visible to mentioned' comment can see it."""
        c = make_test_comment(
            owner=TEST_USER,
            custom_visibility="Visible to mentioned",
            mentions=[TEST_USER_2],
        )
        result = filter_comments_by_visibility(_fetch([c.name]), TEST_USER)
        self.assertEqual([cc.name for cc in result], [c.name])

    def test_visible_to_mentioned_visible_to_mentioned_user(self):
        """A mentioned user can see a 'Visible to mentioned' comment."""
        c = make_test_comment(
            owner=TEST_USER,
            custom_visibility="Visible to mentioned",
            mentions=[TEST_USER_2],
        )
        result = filter_comments_by_visibility(_fetch([c.name]), TEST_USER_2)
        self.assertEqual([cc.name for cc in result], [c.name])

    def test_visible_to_mentioned_hidden_from_non_mentioned_non_owner(self):
        """A user who is neither owner nor mentioned cannot see a 'Visible to mentioned' comment."""
        c = make_test_comment(
            owner=TEST_USER,
            custom_visibility="Visible to mentioned",
            mentions=[TEST_USER_2],
        )
        self.assertEqual(filter_comments_by_visibility(_fetch([c.name]), TEST_USER_3), [])

    def test_administrator_sees_all_visibility_levels(self):
        """Administrator bypasses every visibility filter."""
        private = make_test_comment(owner=TEST_USER, custom_visibility="Visible to only you")
        mentioned = make_test_comment(
            owner=TEST_USER,
            custom_visibility="Visible to mentioned",
            mentions=[TEST_USER_2],
        )
        public = make_test_comment(owner=TEST_USER, custom_visibility="Visible to everyone")

        result = filter_comments_by_visibility(
            _fetch([private.name, mentioned.name, public.name]),
            "Administrator",
        )
        self.assertEqual(
            {c.name for c in result},
            {private.name, mentioned.name, public.name},
        )


class TestAddCommentsInTimelineVisibility(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        make_test_user(TEST_USER)
        make_test_user(TEST_USER_2)
        make_test_tag()

    def test_timeline_applies_visibility_filter(self):
        """add_comments_in_timeline routes comments through filter_comments_by_visibility, so a private comment is excluded for non-owners."""
        public = make_test_comment(
            owner=TEST_USER,
            content="public content",
            custom_visibility="Visible to everyone",
        )
        private = make_test_comment(
            owner=TEST_USER,
            content="private content",
            custom_visibility="Visible to only you",
        )

        doc = frappe._dict(doctype="Tag", name=TEST_TAG)
        docinfo = frappe._dict()
        with as_user(TEST_USER_2):
            add_comments_in_timeline(doc, docinfo)

        timeline_names = {c.name for c in docinfo.comments}
        self.assertIn(public.name, timeline_names)
        self.assertNotIn(private.name, timeline_names)


class TestAddCommentsInTimelineReplyFilter(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        make_test_user(TEST_USER)
        make_test_tag()

    def test_timeline_excludes_replies(self):
        """add_comments_in_timeline returns only top-level comments; entries with a custom_reply_to are not included."""
        parent = make_test_comment(owner=TEST_USER, content="top-level")
        reply = make_test_comment(
            owner=TEST_USER,
            content="reply",
            custom_reply_to=parent.name,
        )

        doc = frappe._dict(doctype="Tag", name=TEST_TAG)
        docinfo = frappe._dict()
        add_comments_in_timeline(doc, docinfo)

        timeline_names = {c.name for c in docinfo.comments}
        self.assertIn(parent.name, timeline_names)
        self.assertNotIn(reply.name, timeline_names)


class TestAddCommentsInTimelineShareLogs(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        make_test_user(TEST_USER)
        make_test_tag()

    def test_timeline_puts_share_entries_in_share_logs(self):
        """Shared and Unshared entries land in docinfo.share_logs, the list Frappe's activity timeline reads."""
        shared = make_test_comment(owner=TEST_USER, comment_type="Shared")
        unshared = make_test_comment(owner=TEST_USER, comment_type="Unshared")

        doc = frappe._dict(doctype="Tag", name=TEST_TAG)
        docinfo = frappe._dict()
        add_comments_in_timeline(doc, docinfo)

        share_log_names = {c.name for c in docinfo.share_logs}
        self.assertLessEqual({shared.name, unshared.name}, share_log_names)


class TestGetThreadParticipants(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        make_test_user(TEST_USER)
        make_test_user(TEST_USER_2)
        make_test_user(TEST_USER_3)
        make_test_tag()

    def test_includes_original_commenter(self):
        """The original commenter is in the participant set."""
        parent = make_test_comment(owner=TEST_USER, content="parent")
        self.assertIn(TEST_USER, get_thread_participants(parent.name))

    def test_includes_thread_repliers(self):
        """Every user who has replied in the thread is in the participant set."""
        parent = make_test_comment(owner=TEST_USER, content="parent")
        make_test_comment(owner=TEST_USER_2, content="r1", custom_reply_to=parent.name)
        make_test_comment(owner=TEST_USER_3, content="r2", custom_reply_to=parent.name)

        result = get_thread_participants(parent.name)
        self.assertIn(TEST_USER_2, result)
        self.assertIn(TEST_USER_3, result)

    def test_includes_mentions_from_original_comment(self):
        """Users mentioned in the original comment are in the participant set."""
        parent = make_test_comment(
            owner=TEST_USER,
            content="hi",
            mentions=[TEST_USER_2, TEST_USER_3],
        )
        result = get_thread_participants(parent.name)
        self.assertIn(TEST_USER_2, result)
        self.assertIn(TEST_USER_3, result)

    def test_none_values_are_dropped(self):
        """A reply without mentions has no mentioned user; None never appears in the returned set."""
        parent = make_test_comment(owner=TEST_USER, content="parent")
        make_test_comment(owner=TEST_USER_2, content="no mentions", custom_reply_to=parent.name)
        self.assertNotIn(None, get_thread_participants(parent.name))

    def test_participants_are_user_ids_not_comment_emails(self):
        """Participants come from `owner` (the user ID), not `comment_email` (an address)."""
        parent = make_test_comment(owner=TEST_USER, content="parent")
        frappe.db.set_value("Comment", parent.name, "comment_email", "someone.else@example.com")

        result = get_thread_participants(parent.name)

        self.assertIn(TEST_USER, result)
        self.assertNotIn("someone.else@example.com", result)

    def test_guest_is_not_a_participant(self):
        """A reply left by a website visitor (owner Guest) notifies no one called Guest."""
        parent = make_test_comment(owner=TEST_USER, content="parent")
        reply = make_test_comment(owner=TEST_USER_2, content="visitor", custom_reply_to=parent.name)
        frappe.db.set_value("Comment", reply.name, "owner", "Guest")

        self.assertNotIn("Guest", get_thread_participants(parent.name))


class TestAddCommentsInTimelineFollowsCore(IntegrationTestCase):
    """The override must keep the docinfo keys and the permission checks of core add_comments."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        make_test_user(TEST_USER)
        make_test_tag()

    def test_fills_every_docinfo_key_core_fills(self):
        """Frappe renamed docinfo.shared to share_logs once; a copy kept the old key and the timeline crashed."""
        make_test_comment(owner=TEST_USER, content="key check")
        doc = frappe._dict(doctype="Tag", name=TEST_TAG)
        core_docinfo = frappe._dict()
        override_docinfo = frappe._dict()

        # helper.core_add_comments is the real core; load.add_comments may already be the override
        helper.core_add_comments(doc, core_docinfo)
        add_comments_in_timeline(doc, override_docinfo)

        # a superset: an older Frappe without a key the override fills (tag_logs before v16.66) still passes
        self.assertLessEqual(set(core_docinfo), set(override_docinfo))

    def test_puts_tag_entries_in_tag_logs(self):
        """Frappe 16.68 reads docinfo.tag_logs for the owners; without it every form failed to open."""
        if "Tag" not in (frappe.get_meta("Comment").get_field("comment_type").options or "").split("\n"):
            self.skipTest("This Frappe has no Tag comments")
        added = make_test_comment(owner=TEST_USER, comment_type="Tag", content="urgent")
        removed = make_test_comment(owner=TEST_USER, comment_type="Tag Removed", content="urgent")
        doc = frappe._dict(doctype="Tag", name=TEST_TAG)
        docinfo = frappe._dict()
        add_comments_in_timeline(doc, docinfo)

        self.assertLessEqual({added.name, removed.name}, {c.name for c in docinfo.tag_logs})

    def test_comments_carry_published(self):
        """Desk's Publish / Unpublish menu item reads `published` from each comment."""
        published = make_test_comment(owner=TEST_USER, content="published check")
        frappe.db.set_value("Comment", published.name, "published", 1)
        doc = frappe._dict(doctype="Tag", name=TEST_TAG)
        docinfo = frappe._dict()
        add_comments_in_timeline(doc, docinfo)

        row = next(c for c in docinfo.comments if c.name == published.name)
        self.assertEqual(row.published, 1)

    def test_honours_comment_permission_hooks(self):
        """A comment type a has_permission hook refuses stays out, as Helpdesk needs for ticket notes."""
        hidden = make_test_comment(owner=TEST_USER, content="internal note")
        doc = frappe._dict(doctype="Tag", name=TEST_TAG)
        docinfo = frappe._dict()

        with mock_patch(
            "frappe.core.doctype.comment.comment.has_controller_permissions",
            side_effect=lambda probe, *args, **kwargs: probe.comment_type != "Comment",
        ):
            add_comments_in_timeline(doc, docinfo)

        self.assertNotIn(hidden.name, {comment.name for comment in docinfo.comments})
