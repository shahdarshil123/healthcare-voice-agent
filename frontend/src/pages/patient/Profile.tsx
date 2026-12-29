import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Alert, Button, Card, CardHeader, ErrorMessage, Field, Input, PageHeader, Spinner } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import type { Dependent, Profile } from "@/lib/types";

type Editable = Pick<Profile, "phone" | "email" | "preferred_language" | "insurance_plan" | "insurance_member_id">;

/** The patient's own details. Name and date of birth are shown but can only be changed by the hospital. */
export function ProfilePage() {
  const queries = useQueryClient();
  const profile = useQuery({ queryKey: ["profile"], queryFn: () => api.get<Profile>("/api/me/profile") });
  const dependents = useQuery({ queryKey: ["dependents"], queryFn: () => api.get<Dependent[]>("/api/me/dependents") });
  const [form, setForm] = useState<Editable | null>(null);

  useEffect(() => {
    if (profile.data && !form) setForm(profile.data);
  }, [profile.data, form]);

  const save = useMutation({
    mutationFn: (changes: Partial<Editable>) => api.patch<Profile>("/api/me/profile", changes),
    onSuccess: (saved) => {
      queries.setQueryData(["profile"], saved);
      setForm(saved);
    },
  });

  if (profile.isLoading || !form) return profile.error ? <ErrorMessage error={profile.error} /> : <Spinner />;
  const p = profile.data!;

  function submit(event: FormEvent) {
    event.preventDefault();
    // Send only what changed. Empty insurance fields mean "no insurance" (null).
    const changes: Partial<Editable> = {};
    for (const key of Object.keys(form!) as (keyof Editable)[]) {
      if (!(key in p)) continue;
      const value = key.startsWith("insurance") ? form![key] || null : form![key];
      if (value !== p[key]) Object.assign(changes, { [key]: value });
    }
    if (Object.keys(changes).length) save.mutate(changes);
  }

  const fieldError = (name: string) =>
    save.error instanceof ApiError ? save.error.fields?.find((f) => f.field === name)?.message : undefined;
  const set = (name: keyof Editable) => (event: { target: { value: string } }) => setForm({ ...form!, [name]: event.target.value });

  return (
    <>
      <PageHeader title="My details" description={`Patient ID ${p.patient_id}`} />
      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title="Contact and insurance" />
          <form onSubmit={submit} className="space-y-4 p-5">
            {save.isSuccess && <Alert tone="green">Saved.</Alert>}
            <ErrorMessage error={save.error} />
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Name" hint="To change it, please contact the hospital.">
                {(id) => <Input id={id} disabled value={`${p.first_name} ${p.last_name}`} />}
              </Field>
              <Field label="Date of birth">{(id) => <Input id={id} disabled value={p.date_of_birth} />}</Field>
              <Field label="Phone" error={fieldError("phone")}>
                {(id) => <Input id={id} type="tel" required value={form.phone} onChange={set("phone")} />}
              </Field>
              <Field label="Email (for appointment letters)" error={fieldError("email")}>
                {(id) => <Input id={id} type="email" required value={form.email} onChange={set("email")} />}
              </Field>
              <Field label="Preferred language" error={fieldError("preferred_language")}>
                {(id) => <Input id={id} required value={form.preferred_language} onChange={set("preferred_language")} />}
              </Field>
              <div />
              <Field label="Insurance plan" hint="Leave empty if you pay yourself." error={fieldError("insurance_plan")}>
                {(id) => <Input id={id} value={form.insurance_plan ?? ""} onChange={set("insurance_plan")} />}
              </Field>
              <Field label="Member ID" error={fieldError("insurance_member_id")}>
                {(id) => <Input id={id} value={form.insurance_member_id ?? ""} onChange={set("insurance_member_id")} />}
              </Field>
            </div>
            <Button type="submit" busy={save.isPending}>
              Save changes
            </Button>
          </form>
        </Card>
        <Card>
          <CardHeader title="Children" description="You can book and manage their visits." />
          <ul className="divide-y divide-slate-100">
            {dependents.data?.length === 0 && <li className="px-5 py-4 text-sm text-slate-500">None on file.</li>}
            {dependents.data?.map((child) => (
              <li key={child.patient_id} className="px-5 py-3 text-sm">
                <p className="font-medium">
                  {child.first_name} {child.last_name}
                </p>
                <p className="text-slate-500">
                  {child.patient_id} · age {child.age}
                </p>
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </>
  );
}
