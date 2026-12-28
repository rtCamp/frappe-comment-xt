import frappe
from frappe.core.doctype.comment.comment import get_document_comments
from frappe.desk.form.load import add_comments as core_add_comments  # rebound by monkey_patch.patch()
from frappe.desk.notifications import extract_mentions
from frappe.desk.notifications import notify_mentions as core_notify_mentions  # rebound by monkey_patch.patch()


def get_mention_user(content):
    if not content:
        return []

    users = extract_mentions(content)
    mention_users = []

    for user in users:
        mention_users.append({"user": user})

    return mention_users


def notify_visible_mentions(
    ref_doctype, ref_name, content, source_doctype=None, source_name=None, previous_content=None
):
    """Core's mention notice, skipped for a private comment: it would send the text to the tagged users."""
    if (
        "frappe_comment_xt" in frappe.get_installed_apps()
        and source_doctype == "Comment"
        and frappe.db.get_value("Comment", source_name, "custom_visibility") == "Visible to only you"
    ):
        return
    return core_notify_mentions(
        ref_doctype,
        ref_name,
        content,
        source_doctype=source_doctype,
        source_name=source_name,
        previous_content=previous_content,
    )


def add_comments_in_timeline(doc, docinfo):
    # patched process-wide; other sites on the bench keep core behaviour
    if "frappe_comment_xt" not in frappe.get_installed_apps():
        return core_add_comments(doc, docinfo)

    # divide comments into separate lists
    docinfo.comments = []
    docinfo.share_logs = []
    docinfo.assignment_logs = []
    docinfo.attachment_logs = []
    docinfo.info_logs = []
    docinfo.tag_logs = []
    docinfo.like_logs = []
    docinfo.workflow_logs = []

    # Get only parent comments; get_document_comments applies the Comment has_permission hooks
    comments = get_document_comments(
        doc.doctype,
        doc.name,
        fields=[
            "name",
            "owner",
            "creation",
            "modified",
            "comment_type",
            "comment_email",
            "comment_by",
            "content",
            "reference_doctype",
            "reference_name",
            "custom_visibility",
            "custom_reply_to",
            "published",
        ],
        extra_filters=[["custom_reply_to", "=", ""]],
    )

    filtered_comments = filter_comments_by_visibility(comments, frappe.session.user)

    for c in filtered_comments:
        match c.comment_type:
            case "Comment":
                c.content = frappe.utils.markdown(c.content)
                docinfo.comments.append(c)
            case "Shared" | "Unshared":
                docinfo.share_logs.append(c)
            case "Assignment Completed" | "Assigned":
                docinfo.assignment_logs.append(c)
            case "Attachment" | "Attachment Removed":
                docinfo.attachment_logs.append(c)
            case "Info" | "Edit" | "Label":
                docinfo.info_logs.append(c)
            case "Tag" | "Tag Removed":
                docinfo.tag_logs.append(c)
            case "Like":
                docinfo.like_logs.append(c)
            case "Workflow":
                docinfo.workflow_logs.append(c)

    return comments


def filter_comments_by_visibility(comments, user):
    """
    Filter comments based on the visibility settings
    Only show comments that the user is allowed to see
    """
    if user == "Administrator":
        return comments

    filtered_comments = []

    # Collect comment names that need mentioned-user check
    mentioned_visibility_comments = [c.name for c in comments if c.custom_visibility == "Visible to mentioned"]

    # Batch fetch all User Group Member records for this user
    user_mentioned_in = set()
    if mentioned_visibility_comments:
        members = frappe.db.get_all(
            "User Group Member",
            filters={
                "user": user,
                "parent": ["in", mentioned_visibility_comments],
                "parenttype": "Comment",
            },
            fields=["parent"],
        )
        user_mentioned_in = {m.parent for m in members}

    # Now filter without additional queries
    for comment in comments:
        if comment.custom_visibility == "Visible to only you":
            if comment.owner == user:
                filtered_comments.append(comment)

        elif comment.custom_visibility == "Visible to mentioned":
            # O(1) lookup instead of query
            if comment.owner == user or comment.name in user_mentioned_in:
                filtered_comments.append(comment)

        else:
            filtered_comments.append(comment)

    return filtered_comments


def get_thread_participants(comment_id: str) -> set:
    """
    Get the participants in a comment thread
    Returns a union of:
    - The original commenter
    - The mentioned users
    - The commenters in the thread
    """
    # Get all comments in the thread
    original_comment = frappe.get_doc("Comment", comment_id)
    thread_comments = frappe.get_all(
        "Comment",
        filters={
            "custom_reply_to": comment_id,
        },
        fields=["owner", "custom_mentions.user"],
    )

    # User IDs, for notifications: `owner` is the author's ID, `comment_email` their address
    mention_users = set()
    mention_users.add(original_comment.owner)
    for comment in thread_comments:
        mention_users.add(comment["owner"])
        mention_users.add(comment["user"])
    mention_users.update(mention.user for mention in original_comment.custom_mentions)
    mention_users.discard(None)
    mention_users.discard("Guest")

    return mention_users
