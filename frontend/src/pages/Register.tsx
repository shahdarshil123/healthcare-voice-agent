import { useState, type FormEvent } from "react";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { Button, ErrorMessage, Field, Input, Spinner } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { HOME, useAuth, type RegisterForm } from "@/lib/auth";
import { AuthCard } from "./Login";

/**
 * Patients create their own account. To prove the patient record is theirs, they give their patient ID (from their
 * appointment letter) and their date of birth; the server checks both against the record.
 */
export function RegisterPage() {
  const { status, user, register } = useAuth();
  const navigate = useNavigate();
  const [form, setForm] = useState<RegisterForm>({ email: "", password: "", patient_id: "", date_of_birth: "" });
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  if (status === "loading") return <Spinner />;
  if (user) return <Navigate to={HOME[user.role]} replace />;

  const fieldError = (name: string) =>
    error instanceof ApiError ? error.fields?.find((f) => f.field === name)?.message : undefined;
  const set = (name: keyof RegisterForm) => (event: { target: { value: string } }) =>
    setForm({ ...form, [name]: event.target.value });

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (form.password !== repeat) {
      setError(new Error("The two passwords are different."));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await register({ ...form, patient_id: form.patient_id.trim().toUpperCase() });
      navigate("/portal", { replace: true });
    } catch (problem) {
      setError(problem);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthCard
      title="Create your patient account"
      footer={
        <>
          Already have an account?{" "}
          <Link to="/login" className="font-medium text-brand-600 hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <form onSubmit={submit} className="space-y-4">
        <ErrorMessage error={error} />
        <Field label="Patient ID" hint="On your appointment letter, e.g. P-1001." error={fieldError("patient_id")}>
          {(id) => <Input id={id} required placeholder="P-1001" value={form.patient_id} onChange={set("patient_id")} />}
        </Field>
        <Field label="Date of birth" error={fieldError("date_of_birth")}>
          {(id) => <Input id={id} type="date" required value={form.date_of_birth} onChange={set("date_of_birth")} />}
        </Field>
        <Field label="Email" error={fieldError("email")}>
          {(id) => <Input id={id} type="email" autoComplete="email" required value={form.email} onChange={set("email")} />}
        </Field>
        <Field label="Password" hint="At least 12 characters. A short sentence works well." error={fieldError("password")}>
          {(id) => (
            <Input id={id} type="password" autoComplete="new-password" required minLength={12} value={form.password} onChange={set("password")} />
          )}
        </Field>
        <Field label="Password again">
          {(id) => (
            <Input id={id} type="password" autoComplete="new-password" required value={repeat} onChange={(e) => setRepeat(e.target.value)} />
          )}
        </Field>
        <Button type="submit" busy={busy} className="w-full">
          Create account
        </Button>
      </form>
    </AuthCard>
  );
}
