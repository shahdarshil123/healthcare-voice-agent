import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { Alert, Button, Card, CardHeader, ErrorMessage, Field, Input, PageHeader } from "@/components/ui";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";

/** Change password. The server then signs this account out everywhere, so we go back to the login page. */
export function AccountPage() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (next !== repeat) {
      setError(new Error("The two new passwords are different."));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/auth/change-password", { current_password: current, new_password: next });
      await logout();
      navigate("/login");
    } catch (problem) {
      setError(problem);
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader title="Password" description={`Signed in as ${user?.email}`} />
      <Card className="max-w-lg">
        <CardHeader title="Change your password" />
        <form onSubmit={submit} className="space-y-4 p-5">
          <Alert tone="blue">After the change you'll be signed out on every device, and sign in again with the new password.</Alert>
          <ErrorMessage error={error} />
          <Field label="Current password">
            {(id) => <Input id={id} type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />}
          </Field>
          <Field label="New password" hint="At least 12 characters.">
            {(id) => <Input id={id} type="password" autoComplete="new-password" required minLength={12} value={next} onChange={(e) => setNext(e.target.value)} />}
          </Field>
          <Field label="New password again">
            {(id) => <Input id={id} type="password" autoComplete="new-password" required value={repeat} onChange={(e) => setRepeat(e.target.value)} />}
          </Field>
          <Button type="submit" busy={busy}>
            Change password
          </Button>
        </form>
      </Card>
    </>
  );
}
