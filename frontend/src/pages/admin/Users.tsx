import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { UserPlus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Alert, Badge, Button, Card, Dialog, Empty, ErrorMessage, Field, Input, Pager, PageHeader, Select, Spinner, Table, Td } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { dateTime } from "@/lib/format";
import type { Page, Role, UserAdmin } from "@/lib/types";
import { useDebounced } from "../staff/Patients";

const LIMIT = 25;

function NewAccountDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const queries = useQueryClient();
  const empty = { email: "", full_name: "", role: "staff" as "staff" | "admin", password: "" };
  const [form, setForm] = useState(empty);
  const create = useMutation({
    mutationFn: () => api.post<UserAdmin>("/api/admin/users", form),
    onSuccess: () => {
      queries.invalidateQueries({ queryKey: ["users"] });
      close();
    },
  });
  function close() {
    setForm(empty);
    create.reset();
    onClose();
  }
  const fieldError = (name: string) =>
    create.error instanceof ApiError ? create.error.fields?.find((f) => f.field === name)?.message : undefined;
  const submit = (event: FormEvent) => (event.preventDefault(), create.mutate());

  return (
    <Dialog open={open} title="New staff account" onClose={close}>
      <form onSubmit={submit} className="space-y-4">
        <Alert tone="blue">Patients create their own accounts. Give this first password to the person; they should change it.</Alert>
        <ErrorMessage error={create.error} />
        <Field label="Full name" error={fieldError("full_name")}>
          {(id) => <Input id={id} required value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} />}
        </Field>
        <Field label="Email" error={fieldError("email")}>
          {(id) => <Input id={id} type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />}
        </Field>
        <Field label="Role" hint="Admins can also manage accounts and read the audit log.">
          {(id) => (
            <Select id={id} value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as "staff" | "admin" })}>
              <option value="staff">Staff</option>
              <option value="admin">Admin</option>
            </Select>
          )}
        </Field>
        <Field label="First password" hint="At least 12 characters." error={fieldError("password")}>
          {(id) => <Input id={id} type="text" autoComplete="off" required minLength={12} value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />}
        </Field>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={close}>
            Cancel
          </Button>
          <Button type="submit" busy={create.isPending}>
            Create account
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Admins: every account, with enable/disable, staff <-> admin, and unlock. The server enforces the safety rules. */
export function UsersPage() {
  const { user: me } = useAuth();
  const queries = useQueryClient();
  const [text, setText] = useState("");
  const [role, setRole] = useState<"" | Role>("");
  const [offset, setOffset] = useState(0);
  const [adding, setAdding] = useState(false);
  const q = useDebounced(text.trim());

  const users = useQuery({
    queryKey: ["users", q, role, offset],
    queryFn: () => api.get<Page<UserAdmin>>("/api/admin/users", { q, role, limit: LIMIT, offset }),
  });
  const change = useMutation({
    mutationFn: ({ id, ...body }: { id: number; is_active?: boolean; role?: "staff" | "admin" }) =>
      api.patch<UserAdmin>(`/api/admin/users/${id}`, body),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["users"] }),
  });
  const unlock = useMutation({
    mutationFn: (id: number) => api.post<UserAdmin>(`/api/admin/users/${id}/unlock`),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["users"] }),
  });

  return (
    <>
      <PageHeader
        title="Accounts"
        description="Disabling an account signs it out everywhere at once."
        action={
          <Button onClick={() => setAdding(true)}>
            <UserPlus className="h-4 w-4" /> New staff account
          </Button>
        }
      />
      <div className="mb-4 flex flex-wrap gap-3">
        <Input className="max-w-xs" placeholder="Email, name or patient ID" aria-label="Search accounts" value={text} onChange={(e) => (setText(e.target.value), setOffset(0))} />
        <Select className="w-40" aria-label="Role" value={role} onChange={(e) => (setRole(e.target.value as "" | Role), setOffset(0))}>
          <option value="">All roles</option>
          <option value="patient">Patients</option>
          <option value="staff">Staff</option>
          <option value="admin">Admins</option>
        </Select>
      </div>
      <div className="mb-4">
        <ErrorMessage error={change.error ?? unlock.error} />
      </div>
      <Card>
        {users.isLoading && <Spinner />}
        <ErrorMessage error={users.error} />
        {users.data?.items.length === 0 && <Empty>No account matches.</Empty>}
        {users.data && users.data.items.length > 0 && (
          <Table head={["Account", "Role", "Status", "Last sign-in", ""]}>
            {users.data.items.map((u) => {
              const isMe = u.id === me?.id;
              return (
                <tr key={u.id}>
                  <Td>
                    <p className="font-medium">
                      {u.full_name} {isMe && <span className="text-xs text-slate-400">(you)</span>}
                    </p>
                    <p className="text-xs text-slate-500">
                      {u.email}
                      {u.patient_id && ` · ${u.patient_id}`}
                    </p>
                  </Td>
                  <Td>
                    {u.role === "patient" || isMe ? (
                      <Badge tone={u.role === "admin" ? "red" : u.role === "staff" ? "green" : "blue"}>{u.role}</Badge>
                    ) : (
                      <Select
                        aria-label={`Role of ${u.email}`}
                        className="h-8 w-28"
                        value={u.role}
                        onChange={(e) => change.mutate({ id: u.id, role: e.target.value as "staff" | "admin" })}
                      >
                        <option value="staff">staff</option>
                        <option value="admin">admin</option>
                      </Select>
                    )}
                  </Td>
                  <Td>
                    {!u.is_active ? <Badge tone="red">disabled</Badge> : u.locked ? <Badge tone="amber">locked</Badge> : <Badge tone="green">active</Badge>}
                  </Td>
                  <Td className="whitespace-nowrap">{dateTime(u.last_login_at)}</Td>
                  <Td className="whitespace-nowrap text-right">
                    {u.locked && (
                      <Button size="sm" variant="secondary" onClick={() => unlock.mutate(u.id)}>
                        Unlock
                      </Button>
                    )}{" "}
                    {!isMe && (
                      <Button
                        size="sm"
                        variant={u.is_active ? "ghost" : "secondary"}
                        className={u.is_active ? "text-red-600" : ""}
                        onClick={() => change.mutate({ id: u.id, is_active: !u.is_active })}
                      >
                        {u.is_active ? "Disable" : "Enable"}
                      </Button>
                    )}
                  </Td>
                </tr>
              );
            })}
          </Table>
        )}
        {users.data && <Pager {...users.data} onChange={setOffset} />}
      </Card>
      <NewAccountDialog open={adding} onClose={() => setAdding(false)} />
    </>
  );
}
