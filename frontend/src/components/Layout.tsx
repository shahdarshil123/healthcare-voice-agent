import {
  CalendarDays,
  CalendarPlus,
  ClipboardList,
  KeyRound,
  LayoutDashboard,
  LogOut,
  MessageCircle,
  ScrollText,
  User as UserIcon,
  Users,
  UsersRound,
  type LucideIcon,
} from "lucide-react";
import { Navigate, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/format";
import type { Role } from "@/lib/types";
import { Badge, Spinner } from "./ui";

interface NavItem {
  to: string;
  text: string;
  icon: LucideIcon;
  roles: Role[];
}

const NAV: NavItem[] = [
  { to: "/portal", text: "My appointments", icon: CalendarDays, roles: ["patient"] },
  { to: "/portal/book", text: "Book a visit", icon: CalendarPlus, roles: ["patient"] },
  { to: "/portal/profile", text: "My details", icon: UserIcon, roles: ["patient"] },
  { to: "/staff", text: "Dashboard", icon: LayoutDashboard, roles: ["staff", "admin"] },
  { to: "/staff/appointments", text: "Appointments", icon: ClipboardList, roles: ["staff", "admin"] },
  { to: "/staff/schedule", text: "Today's schedule", icon: CalendarDays, roles: ["staff", "admin"] },
  { to: "/staff/patients", text: "Patients", icon: UsersRound, roles: ["staff", "admin"] },
  { to: "/staff/book", text: "Front-desk booking", icon: CalendarPlus, roles: ["staff", "admin"] },
  { to: "/admin/users", text: "Accounts", icon: Users, roles: ["admin"] },
  { to: "/admin/audit", text: "Audit log", icon: ScrollText, roles: ["admin"] },
  { to: "/assistant", text: "Assistant", icon: MessageCircle, roles: ["patient", "staff", "admin"] },
  { to: "/account", text: "Password", icon: KeyRound, roles: ["patient", "staff", "admin"] },
];

export function Logo() {
  return (
    <span className="flex items-center gap-2 font-semibold text-slate-900">
      <img src="/favicon.svg" alt="" className="h-7 w-7" />
      CareVoice <span className="text-brand-500">AI</span>
    </span>
  );
}

/** The frame around every signed-in page: the side menu for this role, and the person's name with "Sign out". */
export function Layout() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  if (!user) return null;
  const items = NAV.filter((item) => item.roles.includes(user.role));

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside className="border-b border-slate-200 bg-white md:sticky md:top-0 md:h-screen md:w-60 md:shrink-0 md:border-b-0 md:border-r">
        <div className="px-5 py-4">
          <Logo />
        </div>
        <nav className="flex gap-1 overflow-x-auto px-3 pb-3 md:flex-col md:overflow-visible" aria-label="Main">
          {items.map(({ to, text, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/portal" || to === "/staff"}
              className={({ isActive }) =>
                cn(
                  "flex shrink-0 items-center gap-2.5 rounded-md px-3 py-2 text-sm",
                  isActive ? "bg-brand-50 font-medium text-brand-700" : "text-slate-600 hover:bg-slate-100",
                )
              }
            >
              <Icon className="h-4 w-4" aria-hidden />
              {text}
            </NavLink>
          ))}
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-end gap-3 border-b border-slate-200 bg-white px-6 py-3">
          <span className="text-sm text-slate-700">{user.full_name}</span>
          <Badge tone={user.role === "patient" ? "blue" : user.role === "admin" ? "red" : "green"}>{user.role}</Badge>
          <button
            onClick={async () => {
              await logout();
              navigate("/login");
            }}
            className="flex items-center gap-1.5 rounded-md px-2 py-1 text-sm text-slate-600 hover:bg-slate-100"
          >
            <LogOut className="h-4 w-4" aria-hidden /> Sign out
          </button>
        </header>
        <main className="mx-auto w-full max-w-6xl flex-1 px-6 py-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}

/**
 * Lets a page through only for the given roles. Not signed in: go to the login page (and come back afterwards).
 * Signed in with another role: go to that role's home page. The SERVER checks the role on every request as well;
 * this only avoids showing pages that would fail.
 */
export function RequireRole({ roles }: { roles: Role[] }) {
  const { status, user } = useAuth();
  const location = useLocation();
  if (status === "loading") return <Spinner />;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  if (!roles.includes(user.role)) return <Navigate to="/" replace />;
  return <Outlet />;
}
