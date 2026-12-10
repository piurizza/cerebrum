import { useState } from "react";

/** A plaintext secret (an API token or an invite token) shown exactly
 * once, right after it's minted -- the server never returns it again after
 * this response. Renders the value with a copy button and a persistent
 * warning, rather than a toast that could be missed. */
export function OneTimeSecret({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    await navigator.clipboard.writeText(value);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="one-time-secret">
      <p className="error-text">
        {label} -- copy it now. You won't be able to see it again.
      </p>
      <div className="path-picker-trigger">
        <code className="note-path">{value}</code>
        <button type="button" className="btn btn-sm" onClick={handleCopy}>
          {copied ? "Copied!" : "Copy"}
        </button>
      </div>
    </div>
  );
}
