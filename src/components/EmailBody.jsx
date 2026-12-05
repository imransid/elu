/**
 * EluInstnt — Email body view
 * ============================
 * Shows an email body the way the recipient sees it: rich-template HTML on a
 * white "email page" (.email-paper, sanitized), plain drafts as text. With
 * `paper`, plain text sits on the same page too (template previews).
 * Links don't navigate the app window — hover shows the address.
 */

import { looksLikeHtml, sanitizeHtml } from "../lib/emailHtml.js";

const paperFrame = {
  padding: "16px 18px",
  borderRadius: "var(--radius-md)",
  border: "1px solid var(--color-surface-300)",
};

export default function EmailBody({ body, paper = false, style }) {
  const stopLinks = (e) => {
    if (e.target.closest?.("a")) e.preventDefault();
  };

  if (looksLikeHtml(body)) {
    return (
      <div
        className="email-paper"
        style={{ ...paperFrame, ...style }}
        onClick={stopLinks}
        // Sanitized: formatting tags only, no scripts/handlers (emailHtml.js).
        dangerouslySetInnerHTML={{ __html: sanitizeHtml(body) }}
      />
    );
  }
  return (
    <div
      className={paper ? "email-paper" : undefined}
      style={{
        whiteSpace: "pre-wrap",
        overflowWrap: "anywhere",
        ...(paper
          ? paperFrame
          : { fontSize: 13, lineHeight: 1.6, color: "var(--color-text-secondary)" }),
        ...style,
      }}
    >
      {body}
    </div>
  );
}
