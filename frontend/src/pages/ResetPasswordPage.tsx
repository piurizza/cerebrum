import { type FormEvent, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { errorMessage, resetPassword } from "../api/client";

/** Where an admin's link leads: `/reset-password#<token>`. */
export function ResetPasswordPage() {
  const navigate = useNavigate();
  const [token, setToken] = useState(() => window.location.hash.slice(1));
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(
    token ? null : "This link is not complete. Copy all of it.",
  );

  useEffect(() => {
    // Out of the address bar and the history.
    function hideToken() {
      window.history.replaceState(window.history.state, "", window.location.pathname);
    }
    // Another link pasted here changes only what is after the `#`.
    function takeToken() {
      const given = window.location.hash.slice(1);
      if (!given) return;
      setToken(given);
      setError(null);
      hideToken();
    }
    hideToken();
    window.addEventListener("hashchange", takeToken);
    return () => window.removeEventListener("hashchange", takeToken);
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (password !== again) {
      setError("The two passwords are not the same.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const username = await resetPassword(token, password);
      navigate("/login", { state: { passwordReset: true, username } });
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <div className="auth-page">
      <form className="auth-form" onSubmit={submit}>
        <h1>Set a new password</h1>
        <label className="rename-field">
          New password
          <input
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
          />
        </label>
        <label className="rename-field">
          The same again
          <input
            type="password"
            autoComplete="new-password"
            value={again}
            onChange={(event) => setAgain(event.target.value)}
            required
          />
        </label>
        <button
          type="submit"
          className="btn btn-primary btn-block"
          disabled={busy || token === ""}
        >
          Set password
        </button>
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <p className="auth-switch">
          <Link to="/login">Log in</Link>
        </p>
      </form>
    </div>
  );
}
