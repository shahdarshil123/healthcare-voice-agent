import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Badge, Card, Empty, ErrorMessage, Input, Pager, PageHeader, Select, Spinner, Table, Td } from "@/components/ui";
import { api } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { AuditEvent, Page } from "@/lib/types";
import { useDebounced } from "../staff/Patients";

const LIMIT = 50;

/** Who did what, when, newest first. The log is append-only: the database refuses edits and deletions. */
export function AuditLogPage() {
  const [action, setAction] = useState("");
  const [actor, setActor] = useState("");
  const [outcome, setOutcome] = useState<"" | "success" | "failure">("");
  const [offset, setOffset] = useState(0);
  const filters = { action: useDebounced(action.trim()), actor_user_id: useDebounced(actor.trim()), outcome };

  const events = useQuery({
    queryKey: ["audit", filters, offset],
    queryFn: () => api.get<Page<AuditEvent>>("/api/admin/audit-log", { ...filters, limit: LIMIT, offset }),
  });

  return (
    <>
      <PageHeader title="Audit log" description="Every sign-in, booking, cancellation and account change. It can't be edited or deleted." />
      <div className="mb-4 flex flex-wrap gap-3">
        <Input className="max-w-xs" placeholder="Action, e.g. appointment.cancel" aria-label="Action" value={action} onChange={(e) => (setAction(e.target.value), setOffset(0))} />
        <Input className="w-40" placeholder="User #" inputMode="numeric" aria-label="User number" value={actor} onChange={(e) => (setActor(e.target.value.replace(/\D/g, "")), setOffset(0))} />
        <Select className="w-40" aria-label="Outcome" value={outcome} onChange={(e) => (setOutcome(e.target.value as "" | "success" | "failure"), setOffset(0))}>
          <option value="">Any outcome</option>
          <option value="success">Success</option>
          <option value="failure">Failure</option>
        </Select>
      </div>
      <Card>
        {events.isLoading && <Spinner />}
        <ErrorMessage error={events.error} />
        {events.data?.items.length === 0 && <Empty>No events match.</Empty>}
        {events.data && events.data.items.length > 0 && (
          <Table head={["When", "Who", "Action", "On", "Details"]}>
            {events.data.items.map((event) => (
              <tr key={event.id}>
                <Td className="whitespace-nowrap">{dateTime(event.occurred_at)}</Td>
                <Td className="whitespace-nowrap">
                  {event.actor_user_id ? `user #${event.actor_user_id}` : "—"}
                  {event.ip_address && <p className="text-xs text-slate-400">{event.ip_address}</p>}
                </Td>
                <Td className="whitespace-nowrap">
                  <code className="text-xs">{event.action}</code>{" "}
                  {event.outcome === "failure" && <Badge tone="red">failed</Badge>}
                </Td>
                <Td className="whitespace-nowrap text-xs">{event.target_type ? `${event.target_type} ${event.target_id}` : "—"}</Td>
                <Td>
                  <code className="break-all text-xs text-slate-600">
                    {Object.keys(event.details).length ? JSON.stringify(event.details) : ""}
                  </code>
                </Td>
              </tr>
            ))}
          </Table>
        )}
        {events.data && <Pager {...events.data} onChange={setOffset} />}
      </Card>
    </>
  );
}
