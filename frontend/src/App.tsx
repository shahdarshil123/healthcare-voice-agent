import { lazy, Suspense } from "react";
import { Link, Navigate, Route, Routes } from "react-router-dom";
import { Layout, RequireRole } from "./components/Layout";
import { Spinner } from "./components/ui";
import { HOME, useAuth } from "./lib/auth";
import { AccountPage } from "./pages/Account";
import { AssistantPage } from "./pages/Assistant";
import { LoginPage } from "./pages/Login";
import { RegisterPage } from "./pages/Register";
import { AuditLogPage } from "./pages/admin/AuditLog";
import { UsersPage } from "./pages/admin/Users";
import { MyAppointmentsPage } from "./pages/patient/MyAppointments";
import { BookPage } from "./pages/patient/Book";
import { ProfilePage } from "./pages/patient/Profile";
import { FrontDeskPage } from "./pages/staff/FrontDesk";
import { PatientDetailPage } from "./pages/staff/PatientDetail";
import { PatientsPage } from "./pages/staff/Patients";
import { SchedulePage } from "./pages/staff/Schedule";
import { StaffAppointmentsPage } from "./pages/staff/StaffAppointments";

// The dashboard brings in the chart library (large), so it is downloaded only when a staff member opens it.
const DashboardPage = lazy(() => import("./pages/staff/Dashboard").then((m) => ({ default: m.DashboardPage })));

/** "/" sends each person to their own home page (or to the login page). */
function Home() {
  const { status, user } = useAuth();
  if (status === "loading") return <Spinner />;
  return <Navigate to={user ? HOME[user.role] : "/login"} replace />;
}

function NotFound() {
  return (
    <div className="py-20 text-center">
      <h1 className="text-xl font-semibold">Page not found</h1>
      <Link to="/" className="mt-2 inline-block text-brand-600 hover:underline">
        Go to the home page
      </Link>
    </div>
  );
}

export function App() {
  return (
    <Routes>
      <Route path="/" element={<Home />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/register" element={<RegisterPage />} />

      <Route element={<RequireRole roles={["patient", "staff", "admin"]} />}>
        <Route element={<Layout />}>
          <Route path="/assistant" element={<AssistantPage />} />
          <Route path="/account" element={<AccountPage />} />
        </Route>
      </Route>

      <Route element={<RequireRole roles={["patient"]} />}>
        <Route element={<Layout />}>
          <Route path="/portal" element={<MyAppointmentsPage />} />
          <Route path="/portal/book" element={<BookPage />} />
          <Route path="/portal/profile" element={<ProfilePage />} />
        </Route>
      </Route>

      <Route element={<RequireRole roles={["staff", "admin"]} />}>
        <Route element={<Layout />}>
          <Route path="/staff" element={<Suspense fallback={<Spinner />}><DashboardPage /></Suspense>} />
          <Route path="/staff/appointments" element={<StaffAppointmentsPage />} />
          <Route path="/staff/schedule" element={<SchedulePage />} />
          <Route path="/staff/patients" element={<PatientsPage />} />
          <Route path="/staff/patients/:patientId" element={<PatientDetailPage />} />
          <Route path="/staff/book" element={<FrontDeskPage />} />
        </Route>
      </Route>

      <Route element={<RequireRole roles={["admin"]} />}>
        <Route element={<Layout />}>
          <Route path="/admin/users" element={<UsersPage />} />
          <Route path="/admin/audit" element={<AuditLogPage />} />
        </Route>
      </Route>

      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
