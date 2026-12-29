import { useQuery } from "@tanstack/react-query";
import { CalendarPlus } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AppointmentSummary, CancelDialog, RescheduleDialog } from "@/components/appointments";
import { Button, Card, Empty, ErrorMessage, Pager, PageHeader, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/format";
import type { Appointment, Page } from "@/lib/types";

const TABS = [
  { when: "upcoming", text: "Upcoming" },
  { when: "past", text: "Past" },
  { when: "all", text: "All" },
] as const;

const LIMIT = 10;

/** The patient's appointments (and their children's), with cancel and move buttons on the ones still to come. */
export function MyAppointmentsPage() {
  const { user } = useAuth();
  const [when, setWhen] = useState<(typeof TABS)[number]["when"]>("upcoming");
  const [offset, setOffset] = useState(0);
  const [cancelling, setCancelling] = useState<Appointment | null>(null);
  const [moving, setMoving] = useState<Appointment | null>(null);

  const appointments = useQuery({
    queryKey: ["my-appointments", when, offset],
    queryFn: () => api.get<Page<Appointment>>("/api/me/appointments", { when, limit: LIMIT, offset }),
  });

  return (
    <>
      <PageHeader
        title={`Hello, ${user?.full_name.split(" ")[0]}`}
        description="Your appointments, and your children's."
        action={
          <Link to="/portal/book">
            <Button>
              <CalendarPlus className="h-4 w-4" /> Book a visit
            </Button>
          </Link>
        }
      />
      <div className="mb-4 flex gap-1" role="tablist">
        {TABS.map((tab) => (
          <button
            key={tab.when}
            role="tab"
            aria-selected={when === tab.when}
            onClick={() => (setWhen(tab.when), setOffset(0))}
            className={cn(
              "rounded-md px-3 py-1.5 text-sm",
              when === tab.when ? "bg-white font-medium shadow-sm ring-1 ring-slate-200" : "text-slate-600 hover:bg-slate-100",
            )}
          >
            {tab.text}
          </button>
        ))}
      </div>
      <Card>
        {appointments.isLoading && <Spinner />}
        <ErrorMessage error={appointments.error} />
        {appointments.data?.items.length === 0 && (
          <Empty>{when === "upcoming" ? "No upcoming appointments." : "Nothing to show."}</Empty>
        )}
        <ul className="divide-y divide-slate-100">
          {appointments.data?.items.map((appointment) => (
            <li key={appointment.appointment_id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
              <AppointmentSummary
                appointment={appointment}
                extra={
                  appointment.patient_id !== user?.patient_id && (
                    <p className="mt-1 text-xs font-medium text-brand-600">For your child ({appointment.patient_id})</p>
                  )
                }
              />
              {appointment.can_change && (
                <div className="flex gap-2">
                  <Button size="sm" variant="secondary" onClick={() => setMoving(appointment)}>
                    Move
                  </Button>
                  <Button size="sm" variant="ghost" className="text-red-600" onClick={() => setCancelling(appointment)}>
                    Cancel
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
        {appointments.data && <Pager {...appointments.data} onChange={setOffset} />}
      </Card>
      <CancelDialog appointment={cancelling} base="/api/me" onClose={() => setCancelling(null)} />
      <RescheduleDialog appointment={moving} base="/api/me" onClose={() => setMoving(null)} />
    </>
  );
}
