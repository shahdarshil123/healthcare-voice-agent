import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Card, CardHeader, ErrorMessage, PageHeader, Spinner, Table, Td } from "@/components/ui";
import { api } from "@/lib/api";
import { axisDay, label, shortDay, usd } from "@/lib/format";
import type { Dashboard } from "@/lib/types";

// Chart styling (one series per chart, so one colour and no legend; grid and axes stay quiet).
const SERIES = "#257de0";
const GRID = "#e2e8f0";
const AXIS_TEXT = { fill: "#64748b", fontSize: 12 };

function Tile({ name, value, note }: { name: string; value: ReactNode; note?: string }) {
  return (
    <Card className="p-4">
      <p className="text-sm text-slate-500">{name}</p>
      <p className="mt-1 text-2xl font-semibold tabular-nums text-slate-900">{value}</p>
      {note && <p className="mt-0.5 text-xs text-slate-400">{note}</p>}
    </Card>
  );
}

function ChartTooltip({ active, payload }: { active?: boolean; payload?: { value: number; payload: { name: string } }[] }) {
  if (!active || !payload?.length) return null;
  const name = payload[0].payload.name; // the full name ("Wed, Oct 21"), not the short axis label
  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2 text-xs shadow-md">
      <p className="font-medium text-slate-900">{name}</p>
      <p className="text-slate-600">
        {payload[0].value} booked
      </p>
    </div>
  );
}

/** A chart card with a "Table" switch: the same numbers as a table, for screen readers and exact values. */
function ChartCard({
  title,
  description,
  rows,
  chart,
}: {
  title: string;
  description: string;
  rows: { name: string; booked: number }[];
  chart: ReactNode;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <Card>
      <CardHeader
        title={title}
        description={description}
        action={
          <button className="text-sm text-brand-600 hover:underline" onClick={() => setAsTable(!asTable)}>
            {asTable ? "Chart" : "Table"}
          </button>
        }
      />
      {asTable ? (
        <Table head={["", "Booked"]}>
          {rows.map((row) => (
            <tr key={row.name}>
              <Td>{row.name}</Td>
              <Td className="tabular-nums">{row.booked}</Td>
            </tr>
          ))}
        </Table>
      ) : (
        <div className="h-64 p-4" role="img" aria-label={`${title}: ${rows.map((r) => `${r.name} ${r.booked}`).join(", ")}`}>
          {chart}
        </div>
      )}
    </Card>
  );
}

export function DashboardPage() {
  const board = useQuery({ queryKey: ["dashboard"], queryFn: () => api.get<Dashboard>("/api/staff/dashboard"), refetchInterval: 60_000 });

  if (board.isLoading) return <Spinner />;
  if (!board.data) return <ErrorMessage error={board.error} />;
  const d = board.data;
  const today = Object.values(d.today_by_status).reduce((sum, n) => sum + n, 0);
  const days = d.next_14_days.map((day) => ({ name: shortDay(day.day), tick: axisDay(day.day), booked: day.booked }));
  const departments = d.next_30_days_by_department.map((row) => ({ name: row.department, booked: row.booked }));
  const accounts = Object.entries(d.active_accounts)
    .map(([role, n]) => `${n} ${role}`)
    .join(" · ");

  return (
    <>
      <PageHeader title="Dashboard" description={`Hospital day ${shortDay(d.today)}. Updates every minute.`} />

      <div className="mb-6 grid grid-cols-2 gap-4 lg:grid-cols-5">
        <Tile
          name="Appointments today"
          value={today}
          note={Object.entries(d.today_by_status).map(([status, n]) => `${n} ${label(status).toLowerCase()}`).join(" · ") || "None"}
        />
        <Tile name="Booked, next 7 days" value={d.upcoming_7_days} />
        <Tile
          name="No-show rate, last 30 days"
          value={d.last_30_days.no_show_rate === null ? "—" : `${Math.round(d.last_30_days.no_show_rate * 100)}%`}
          note={`${d.last_30_days.no_show} missed of ${d.last_30_days.completed + d.last_30_days.no_show}`}
        />
        <Tile name="Late fees, last 30 days" value={usd(d.last_30_days.late_fees_usd)} note={`${d.last_30_days.cancelled} cancellations`} />
        <Tile name="Patients" value={d.patients} note={accounts ? `Accounts: ${accounts}` : undefined} />
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <ChartCard
          title="Bookings per day"
          description="Booked appointments, the next 14 days"
          rows={days}
          chart={
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={days} margin={{ top: 4, right: 4, bottom: 0, left: -20 }} barCategoryGap={2}>
                <CartesianGrid vertical={false} stroke={GRID} />
                <XAxis dataKey="tick" tick={AXIS_TEXT} tickLine={false} axisLine={{ stroke: GRID }} interval={1} />
                <YAxis allowDecimals={false} tick={AXIS_TEXT} tickLine={false} axisLine={false} />
                <Tooltip content={<ChartTooltip />} cursor={{ fill: "#f1f5f9" }} />
                <Bar dataKey="booked" fill={SERIES} radius={[4, 4, 0, 0]} maxBarSize={24} />
              </BarChart>
            </ResponsiveContainer>
          }
        />
        <ChartCard
          title="Bookings per department"
          description="Booked appointments, the next 30 days"
          rows={departments}
          chart={
            departments.length === 0 ? (
              <p className="py-20 text-center text-sm text-slate-500">Nothing booked.</p>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={departments} layout="vertical" margin={{ top: 4, right: 16, bottom: 0, left: 0 }}>
                  <CartesianGrid horizontal={false} stroke={GRID} />
                  <XAxis type="number" allowDecimals={false} tick={AXIS_TEXT} tickLine={false} axisLine={false} />
                  <YAxis type="category" dataKey="name" width={120} tick={AXIS_TEXT} tickLine={false} axisLine={{ stroke: GRID }} />
                  <Tooltip content={<ChartTooltip />} cursor={{ fill: "#f1f5f9" }} />
                  <Bar dataKey="booked" fill={SERIES} radius={[0, 4, 4, 0]} maxBarSize={24} />
                </BarChart>
              </ResponsiveContainer>
            )
          }
        />
      </div>
    </>
  );
}
