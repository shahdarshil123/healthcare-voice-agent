import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useDepartments } from "@/components/appointments";
import { Button, Card, CardHeader, Empty, ErrorMessage, Input, PageHeader, Select, Spinner, StatusBadge } from "@/components/ui";
import { api } from "@/lib/api";
import { addDays, clock, label, shortDay } from "@/lib/format";
import type { Dashboard, DoctorDay } from "@/lib/types";

/** One day at the hospital: each doctor working, their shifts, and who is booked when. */
export function SchedulePage() {
  const departments = useDepartments();
  // "Today" is the HOSPITAL's day (from the server), not this computer's.
  const board = useQuery({ queryKey: ["dashboard"], queryFn: () => api.get<Dashboard>("/api/staff/dashboard") });
  const [chosenDay, setChosenDay] = useState("");
  const [departmentId, setDepartmentId] = useState("");
  const day = chosenDay || board.data?.today || "";

  const schedule = useQuery({
    queryKey: ["schedule", day, departmentId],
    queryFn: () => api.get<DoctorDay[]>("/api/staff/schedule", { day, department_id: departmentId }),
    enabled: Boolean(day),
  });

  return (
    <>
      <PageHeader
        title="Schedule"
        description={day ? shortDay(day) : undefined}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" size="sm" aria-label="Previous day" onClick={() => setChosenDay(addDays(day, -1))} disabled={!day}>
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <Input type="date" aria-label="Day" value={day} onChange={(e) => setChosenDay(e.target.value)} className="h-8 w-40" />
            <Button variant="secondary" size="sm" aria-label="Next day" onClick={() => setChosenDay(addDays(day, 1))} disabled={!day}>
              <ChevronRight className="h-4 w-4" />
            </Button>
            <Select aria-label="Department" value={departmentId} onChange={(e) => setDepartmentId(e.target.value)} className="h-8 w-48">
              <option value="">All departments</option>
              {departments.data?.map((d) => (
                <option key={d.department_id} value={d.department_id}>
                  {d.name}
                </option>
              ))}
            </Select>
          </div>
        }
      />
      {(schedule.isLoading || board.isLoading) && <Spinner />}
      <ErrorMessage error={schedule.error ?? board.error} />
      {schedule.data?.length === 0 && (
        <Card>
          <Empty>No doctor works that day.</Empty>
        </Card>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        {schedule.data?.map((doctor) => (
          <Card key={doctor.doctor_id}>
            <CardHeader
              title={doctor.doctor_name}
              description={`${doctor.department} · ${doctor.shifts.map((s) => `${s.starts}–${s.ends}`).join(", ") || "no shift"}`}
            />
            {doctor.appointments.length === 0 ? (
              <Empty>Nothing booked.</Empty>
            ) : (
              <ul className="divide-y divide-slate-100">
                {doctor.appointments.map((a) => (
                  <li key={a.appointment_id} className="flex items-center gap-4 px-5 py-2.5 text-sm">
                    <span className="w-12 font-medium tabular-nums">{clock(a.starts_at)}</span>
                    <span className="min-w-0 flex-1">
                      <Link to={`/staff/patients/${a.patient_id}`} className="text-brand-600 hover:underline">
                        {a.patient_name}
                      </Link>
                      <span className="text-slate-500">
                        {" "}
                        · {label(a.appointment_type)} · {a.duration_minutes} min
                      </span>
                    </span>
                    <StatusBadge status={a.status} />
                  </li>
                ))}
              </ul>
            )}
          </Card>
        ))}
      </div>
    </>
  );
}
