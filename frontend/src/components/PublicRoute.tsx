import { Navigate, Outlet } from "react-router-dom";
import { useAuth } from "../contexts/AuthContext";
import AuthLoader from "../components/auth/AuthLoader"

export function PublicRoute() {
  const { user, loading } = useAuth();

  if (loading) {
    return <AuthLoader />;
  }

  if (user) {
    return <Navigate to="/" replace />;
  }

  return <Outlet />;
}