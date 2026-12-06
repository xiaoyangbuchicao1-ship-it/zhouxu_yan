import { lazy, Suspense } from "react";
import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Toaster } from "../shared/ui/toaster";
import { Toaster as Sonner } from "sonner";
import { TooltipProvider } from "../shared/ui/tooltip";
import { saveSession } from "../shared/auth/auth-session";
import LandingPage from "../features/landing/LandingPage";
import AuthDoorLayout from "../features/auth/AuthDoorStage";
import AuthPage from "../features/auth/AuthPage";
import AdminLoginPage from "../features/auth/AdminLoginPage";
import { AdminApiError } from "../features/admin/api/admin-api";
import AdminLayout from "../features/admin/AdminLayout";
import AdminOverviewPage from "../features/admin/AdminOverviewPage";
import AdminObservabilityPage from "../features/admin/observability/AdminObservabilityPage";
import AdminAccountsPage from "../features/admin/accounts/AdminAccountsPage";
import AdminAccountConversationsPage from "../features/admin/conversations/AdminAccountConversationsPage";
import AdminConversationDetailPage from "../features/admin/conversations/AdminConversationDetailPage";
import AdminModelsPage from "../features/admin/models/AdminModelsPage";
import AdminSkillsPage from "../features/admin/AdminSkillsPage";
import AdminToolsPage from "../features/admin/AdminToolsPage";
import AdminDataPage from "../features/admin/AdminDataPage";
import AdminAuditPage from "../features/admin/AdminAuditPage";
import NotFoundPage from "./NotFoundPage";

const WorkspacePage = lazy(() => import("../features/workspace/WorkspacePage"));

function signOutWhenExpired(error: unknown) {
  if (error instanceof AdminApiError && error.status === 401 && error.code === "authentication_required") {
    saveSession(null, "登录已失效，请重新登录。");
  }
}

const queryClient = new QueryClient({
  queryCache: new QueryCache({ onError: signOutWhenExpired }),
  mutationCache: new MutationCache({ onError: signOutWhenExpired }),
});

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <Toaster />
        <Sonner />
        <BrowserRouter>
          <Routes>
            <Route path="/" element={<LandingPage />} />
            <Route element={<AuthDoorLayout />}>
              <Route path="/login" element={<AuthPage mode="login" />} />
              <Route path="/register" element={<AuthPage mode="register" />} />
              <Route path="/account" element={<AuthPage mode="account" />} />
              <Route path="/admin/login" element={<AdminLoginPage />} />
            </Route>
            <Route
              path="/workspace/*"
              element={
                <Suspense fallback={<div role="status" style={{ minHeight: "100dvh", display: "grid", placeItems: "center", background: "#080c10", fontSize: 16 }}>正在打开工作台…</div>}>
                  <WorkspacePage />
                </Suspense>
              }
            />
            <Route path="/admin" element={<AdminLayout />}>
              <Route index element={<Navigate to="/admin/overview" replace />} />
              <Route path="overview" element={<AdminOverviewPage />} />
              <Route path="observability" element={<AdminObservabilityPage />} />
              <Route path="accounts" element={<AdminAccountsPage />} />
              <Route path="accounts/:accountId/conversations" element={<AdminAccountConversationsPage />} />
              <Route path="accounts/:accountId/conversations/:conversationId" element={<AdminConversationDetailPage />} />
              <Route path="models" element={<AdminModelsPage />} />
              <Route path="skills" element={<AdminSkillsPage />} />
              <Route path="tools" element={<AdminToolsPage />} />
              <Route path="data" element={<AdminDataPage />} />
              <Route path="audit" element={<AdminAuditPage />} />
            </Route>
            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </BrowserRouter>
      </TooltipProvider>
    </QueryClientProvider>
  );
}
