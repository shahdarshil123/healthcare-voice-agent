import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { CancelDialog, RescheduleDialog, useDepartments, useDoctors } from "@/components/appointments";
import { Button, Card, Empty, ErrorMessage, Field, Input, Pager, PageHeader, Select, Spinner, StatusBadge, Table, Td } from "@/components/ui";
import { api } from "@/lib/api";
import { label } from "@/lib/format";
import type { AppointmentStatus, Page, StaffAppointment } from "@/lib/types";

const LIMIT = 25;

/** Every appointment, filtered; staff mark attendance, cancel (and may waive a late fee) and move appointments. */
export function StaffAppointmentsPage() {
  const queries = useQueryClient();
  const departments = useDepartments();
  const doctors = useDoctors();
  const [filters, setFilters] = useState({ day_from: "", day_to: "", department_id: "", doctor_id: "", patient_id: "", status: "" });
  const [offset, setOffset] = useState(0);
  const [cancelling, setCancelling] = useState<StaffAppointment | null>(null);
  const [moving, setMoving] = useState<StaffAppointment | null>(null);

  const list = useQuery({
    queryKey: ["staff-appointments", filters, offset],
    queryFn: () => api.get<Page<StaffAppointment>>("/api/staff/appointments", { ...filters, limit: LIMIT, offset }),
  });
  const attendance = useMutation({
    mutationFn: ({ id, status }: { id: string; status: "completed" | "no_show" }) =>
      api.post<StaffAppointment>(`/api/staff/appointments/${id}/attendance`, { status }),
    onSuccess: () => queries.invalidateQueries(),
  });

  const set = (name: keyof typeof filters) => (event: { target: { value: string } }) => {
    setFilters({ ...filters, [name]: event.target.value, ...(name === "department_id" ? { doctor_id: "" } : {}) });
    setOffset(0);
  };
  // Booked but no longer changeable = it has started (by the SERVER's clock, which may be frozen for the demo data).
  const started = (a: StaffAppointment) => a.status === "booked" && !a.can_change;

  return (
    <>
      <PageHeader title="Appointments" description="All appointments, soonest first. Times are hospital time." />
      <Card className="mb-4 p-4">
        <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <Field label="From">{(id) => <Input id={id} type="date" value={filters.day_from} onChange={set("day_from")} />}</Field>
          <Field label="To">{(id) => <Input id={id} type="date" value={filters.day_to} onChange={set("day_to")} />}</Field>
          <Field label="Department">
            {(id) => (
              <Select id={id} value={filters.department_id} onChange={set("department_id")}>
                <option value="">All</option>
                {departments.data?.map((d) => (
                  <option key={d.department_id} value={d.department_id}>
                    {d.name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Doctor">
            {(id) => (
              <Select id={id} value={filters.doctor_id} onChange={set("doctor_id")}>
                <option value="">All</option>
                {doctors.data
                  ?.filter((d) => !filters.department_id || d.department_id === filters.department_id)
                  .map((d) => (
                    <option key={d.doctor_id} value={d.doctor_id}>
                      {d.name}
                    </option>
                  ))}
              </Select>
            )}
          </Field>
          <Field label="Patient ID">{(id) => <Input id={id} placeholder="P-1001" value={filters.patient_id} onChange={set("patient_id")} />}</Field>
          <Field label="Status">
            {(id) => (
              <Select id={id} value={filters.status} onChange={set("status")}>
                <option value="">All</option>
                {(["booked", "completed", "no_show", "cancelled"] as AppointmentStatus[]).map((s) => (
                  <option key={s} value={s}>
                    {label(s)}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </div>
      </Card>

      <ErrorMessage error={attendance.error} />
      <Card className="mt-4">
        {list.isLoading && <Spinner />}
        <ErrorMessage error={list.error} />
        {list.data?.items.length === 0 && <Empty>No appointments match.</Empty>}
        {list.data && list.data.items.length > 0 && (
          <Table head={["When", "Patient", "Visit", "Status", ""]}>
            {list.data.items.map((a) => (
              <tr key={a.appointment_id}>
                <Td>
                  <p className="font-medium">{a.when}</p>
                  <p className="text-xs text-slate-400">{a.appointment_id}</p>
                </Td>
                <Td>
                  <Link to={`/staff/patients/${a.patient_id}`} className="text-brand-600 hover:underline">
                    {a.patient_name}
                  </Link>
                  <p className="text-xs text-slate-400">{a.patient_id}</p>
                </Td>
                <Td>
                  <p>
                    {label(a.appointment_type)} · {a.duration_minutes} min{a.mode === "telehealth" && " · video"}
                  </p>
                  <p className="text-xs text-slate-500">
                    {a.doctor_name} · {a.department}
                  </p>
                </Td>
                <Td>
                  <StatusBadge status={a.status} />
                  {a.cancellation_fee_usd ? <p className="mt-1 text-xs text-amber-700">fee ${a.cancellation_fee_usd}</p> : null}
                </Td>
                <Td className="whitespace-nowrap text-right">
                  {started(a) && (
                    <span className="inline-flex gap-1">
                      <Button size="sm" variant="secondary" onClick={() => attendance.mutate({ id: a.appointment_id, status: "completed" })}>
                        Attended
                      </Button>
                      <Button size="sm" variant="secondary" onClick={() => attendance.mutate({ id: a.appointment_id, status: "no_show" })}>
                        No-show
                      </Button>
                    </span>
                  )}
                  {a.can_change && (
                    <span className="inline-flex gap-1">
                      <Button size="sm" variant="secondary" onClick={() => setMoving(a)}>
                        Move
                      </Button>
                      <Button size="sm" variant="ghost" className="text-red-600" onClick={() => setCancelling(a)}>
                        Cancel
                      </Button>
                    </span>
                  )}
                </Td>
              </tr>
            ))}
          </Table>
        )}
        {list.data && <Pager {...list.data} onChange={setOffset} />}
      </Card>
      <CancelDialog appointment={cancelling} base="/api/staff" onClose={() => setCancelling(null)} />
      <RescheduleDialog appointment={moving} base="/api/staff" onClose={() => setMoving(null)} />
    </>
  );
}
