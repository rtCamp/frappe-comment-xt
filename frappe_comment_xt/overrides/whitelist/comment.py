from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.core.doctype.file.utils import extract_images_from_html
from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification
from frappe.desk.form.document_follow import follow_document
from frappe.utils import strip_html_tags
from frappe.utils.html_utils import clean_email_html

from frappe_comment_xt.helpers.comment import filter_comments_by_visibility, get_mention_user, get_thread_participants

if TYPE_CHECKING:
    from frappe.core.doctype.comment.comment import Comment


def get_author_email(user: str) -> str | None:
    """A comment author's `comment_email`: their address, as Frappe stores it.

    Administrator and Guest keep their ID, as Frappe does. Everyone else gets `User.email`,
    which from Frappe v17 is not their user ID.
    """
    if user in ("Administrator", "Guest"):
        return user
    return frappe.get_cached_value("User", user, "email")


@frappe.whitelist(methods=["POST", "PUT"])
def add_comment_override(
    reference_doctype: str,
    reference_name: str,
    content: str,
    comment_email: str,
    comment_by: str,
    custom_visibility: str = "Visible to everyone",
    custom_reply_to: str | None = None,
) -> Comment:
    """Allow logged user with permission to read document to add a comment

    `comment_email` and `comment_by` are ignored: the author is the session user, as in
    Frappe's own `add_comment`, so no one can post as someone else.
    """
    reference_doc = frappe.get_doc(reference_doctype, reference_name)
    reference_doc.check_permission()

    if custom_reply_to:
        parent = frappe.db.get_value(
            "Comment",
            custom_reply_to,
            ["reference_doctype", "reference_name"],
            as_dict=True,
        )
        if not parent:
            frappe.throw(_("This comment was deleted. Reload to see the latest comments."))
        if (parent.reference_doctype, parent.reference_name) != (
            reference_doctype,
            reference_name,
        ):
            frappe.throw(
                _("Cannot reply to a comment on another document"),
                frappe.PermissionError,
            )

    # the request also sends these two; never trust them, or a user can post under another name
    comment_email = get_author_email(frappe.session.user)
    comment_by = frappe.utils.get_fullname()

    comment = frappe.new_doc("Comment")
    mentions = get_mention_user(content)
    comment_content = extract_images_from_html(reference_doc, content, is_private=True)
    comment.update(
        {
            "comment_type": "Comment",
            "reference_doctype": reference_doctype,
            "reference_name": reference_name,
            "comment_email": comment_email,
            "comment_by": comment_by,
            "content": comment_content,
            "custom_visibility": custom_visibility,
            "custom_mentions": mentions,
            "custom_reply_to": custom_reply_to,
        }
    )
    comment.insert(ignore_permissions=True)

    if frappe.get_cached_value("User", frappe.session.user, "follow_commented_documents"):
        follow_document(comment.reference_doctype, comment.reference_name)

    try:
        # Notify thread participants if the comment is visible to everyone
        # and the comment is a reply to another comment
        # For 'visible to mentioned' comments, the notification is sent to mentioned by default
        if custom_reply_to and custom_visibility == "Visible to everyone":
            participants = get_thread_participants(custom_reply_to)
            if participants:
                notification_doc = {
                    "type": "Mention",
                    "document_type": reference_doctype,
                    "document_name": reference_name,
                    "subject": f"{frappe.bold(comment_by)} replied in thread: {strip_html_tags(clean_email_html(comment_content))}",
                    "from_user": frappe.session.user,
                    "email_content": content,
                }

                for mention in mentions:
                    participants.discard(mention["user"])
                # Remove the current user from notification recipients
                participants.discard(frappe.session.user)
                if participants:
                    # enqueue_create_notification matches User.email, not the user ID: without this,
                    # any user whose ID is not their email (Administrator today, or everyone from v17) is skipped
                    recipients = frappe.get_all("User", filters={"name": ["in", list(participants)]}, pluck="email")
                    enqueue_create_notification(recipients, notification_doc)
    except Exception as e:
        frappe.log_error(
            "Error sending Comment Thread notification",
            frappe.get_traceback() + f"\n\nNotification Error: {e}",
        )

    return comment


@frappe.whitelist()
def update_comment_override(name: str, content: str, custom_visibility: str = ""):
    """allow only owner to update comment"""

    # We are overriding the default Frappe update call because there's no way to store this information with a JavaScript override.

    if not custom_visibility:
        return None

    doc = frappe.get_doc("Comment", name)

    if frappe.session.user not in ["Administrator", doc.owner]:
        frappe.throw(frappe._("Comment can only be edited by the owner"), frappe.PermissionError)

    if doc.reference_doctype and doc.reference_name:
        reference_doc = frappe.get_doc(doc.reference_doctype, doc.reference_name)
        reference_doc.check_permission()

        doc.content = extract_images_from_html(reference_doc, content, is_private=True)
    else:
        doc.content = content

    doc.set("custom_mentions", get_mention_user(doc.content))
    doc.set("custom_visibility", custom_visibility)

    doc.save(ignore_permissions=True)


@frappe.whitelist()
def get_comment_visibility(name: str):
    """allow only owner to update comment"""

    doc = frappe.get_doc("Comment", name)

    if frappe.session.user not in ["Administrator", doc.owner]:
        return None

    return {"custom_visibility": doc.custom_visibility}


@frappe.whitelist()
def get_all_replies(reference_doctype: str, reference_name: str):
    """Get all replies for a comment in a structured format"""

    if not frappe.db.exists(reference_doctype, reference_name):
        return {}

    frappe.has_permission(reference_doctype, "read", doc=reference_name, throw=True)

    replies = frappe.get_all(
        "Comment",
        filters={
            "reference_doctype": reference_doctype,
            "reference_name": reference_name,
        },
        fields=[
            "name",
            "owner",
            "creation",
            "modified",
            "comment_type",
            "comment_email",
            "comment_by",
            "content",
            "custom_reply_to",
            "custom_visibility",
        ],
        order_by="creation DESC",
    )
    filtered_replies = filter_comments_by_visibility(replies, frappe.session.user)

    # Create a dictionary to store the structured comments
    structured_comments = dict()

    for reply in filtered_replies:
        if reply["custom_reply_to"]:
            structured_comments.setdefault(reply["custom_reply_to"], [])
            structured_comments[reply["custom_reply_to"]].append(reply)

    return structured_comments
