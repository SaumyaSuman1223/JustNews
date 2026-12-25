import Link from "next/link";

import { decideCommentAction, unblockAuthorAction } from "@/lib/adminActions";
import { requireAdmin } from "@/lib/adminGuard";
import { getBlockedAuthors, getWaitingComments } from "@/lib/api";
import { REMOVAL_REASONS } from "@/lib/comments";
import { t } from "@/lib/i18n";

export const metadata = { title: "Comments · Admin" };

const HELD_FOR: Record<string, string> = {
  first: "First comment",
  link: "Contains a link",
  repeat: "Same text twice",
  words: "Listed word",
  reports: "Reported by readers",
};

function when(iso: string): string {
  return new Date(iso).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

export default async function AdminCommentsPage({
  searchParams,
}: {
  searchParams: Promise<{ cursor?: string }>;
}) {
  const access = await requireAdmin();
  if (!access.ok) return access.element;

  const { cursor } = await searchParams;
  const [page, blocked] = await Promise.all([
    getWaitingComments(access.auth, cursor),
    getBlockedAuthors(access.auth),
  ]);

  return (
    <>
      <h1 style={{ fontFamily: "var(--font-display)", fontSize: "1.4rem" }}>
        Comments waiting for review
      </h1>
      <p style={{ color: "var(--text-muted)", fontSize: "0.85rem" }}>
        Oldest first. A held comment is hidden from everyone but its writer and admins; a reported
        one still shows until three readers report it. The writer is told the reason for a removal.
        Removing and blocking also stops them from commenting again.
      </p>

      {page === null ? (
        <p className="notice" role="status">
          The queue could not be loaded, so there may be comments waiting. Reload to try again.
        </p>
      ) : page.items.length === 0 ? (
        <p className="empty">Nothing is waiting.</p>
      ) : (
        <ul style={{ listStyle: "none", margin: 0, padding: 0, maxWidth: "44rem" }}>
          {page.items.map((item) => (
            <li
              key={item.id}
              style={{
                display: "grid",
                gap: "0.5rem",
                paddingBlock: "1rem",
                borderBlockEnd: "1px solid var(--border)",
              }}
            >
              <p style={{ margin: 0, fontSize: "0.85rem", color: "var(--text-muted)" }}>
                <strong style={{ color: "var(--text)" }}>
                  <bdi>{item.author_name ?? "Deleted account"}</bdi>
                </strong>
                {" · "}
                {when(item.created_at)}
                {" · "}
                {item.status === "visible"
                  ? "Reported, still showing"
                  : (HELD_FOR[item.held_for ?? ""] ?? "Held")}
                {item.report_reasons.length > 0 && ` (${item.report_reasons.join(", ")})`}
              </p>
              {item.reply_to_body && (
                <p
                  dir="auto"
                  style={{
                    margin: 0,
                    fontSize: "0.85rem",
                    color: "var(--text-muted)",
                    overflowWrap: "anywhere",
                  }}
                >
                  In reply to: {item.reply_to_body}
                </p>
              )}
              <p
                lang={item.language}
                dir="auto"
                style={{ margin: 0, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
              >
                {item.body}
              </p>
              <p style={{ margin: 0, fontSize: "0.85rem" }}>
                On <Link href={`/en/a/${item.article_id}`}>{item.article_title}</Link>
              </p>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem" }}>
                <form action={decideCommentAction.bind(null, item.id, "approve")}>
                  <button type="submit" className="button button--secondary">
                    {item.status === "visible" ? "Keep" : "Approve"}
                  </button>
                </form>
                <form
                  action={decideCommentAction.bind(null, item.id, "remove")}
                  style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem" }}
                >
                  <select
                    name="reason"
                    required
                    defaultValue=""
                    aria-label="Reason, shown to the writer"
                  >
                    <option value="" disabled>
                      Reason to remove
                    </option>
                    {REMOVAL_REASONS.map((reason) => (
                      <option key={reason} value={reason}>
                        {t("en", `comments.reason.${reason}`)}
                      </option>
                    ))}
                  </select>
                  <button type="submit" className="button button--secondary">
                    Remove
                  </button>
                  {item.author_id && (
                    <button
                      type="submit"
                      className="button button--secondary"
                      formAction={decideCommentAction.bind(null, item.id, "block")}
                    >
                      Remove and block
                    </button>
                  )}
                </form>
              </div>
            </li>
          ))}
        </ul>
      )}
      {page?.next_cursor && (
        <Link
          className="button button--secondary"
          href={`/admin/comments?cursor=${encodeURIComponent(page.next_cursor)}`}
        >
          Next
        </Link>
      )}

      <h2 style={{ fontFamily: "var(--font-display)", fontSize: "1.1rem" }}>Blocked writers</h2>
      {blocked === null ? (
        <p className="notice" role="status">
          The list could not be loaded.
        </p>
      ) : blocked.length === 0 ? (
        <p className="empty">Nobody is blocked.</p>
      ) : (
        <div className="admin-table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>Writer</th>
                <th>Blocked</th>
                <th>Decision</th>
              </tr>
            </thead>
            <tbody>
              {blocked.map((author) => (
                <tr key={author.user_id}>
                  <td>
                    <bdi>{author.display_name}</bdi>
                  </td>
                  <td>{when(author.blocked_at)}</td>
                  <td>
                    <form action={unblockAuthorAction.bind(null, author.user_id)}>
                      <button type="submit" className="card__action">
                        Unblock
                      </button>
                    </form>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
