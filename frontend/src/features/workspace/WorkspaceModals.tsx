import { Plus } from "lucide-react";
import { Modal } from "../../shared/workspace/Primitives";
import type { Conversation as Chat, Resource } from "./api/workbench-api";
import type { useWorkspace } from "./hooks/use-workspace";
import { ResourcePreview } from "./ResourcePreview";
import Sidebar, { type SidebarProps } from "./Sidebar";

export interface Confirmation {
  title: string;
  description: string;
  action: string;
  run: () => Promise<unknown>;
}

type Workspace = ReturnType<typeof useWorkspace>;

export function WorkspaceModals({
  ws,
  sidebarProps,
  panel,
  mobileNav,
  setMobileNav,
  materials,
  setMaterials,
  narrow,
  library,
  officePage,
  confirmation,
  setConfirmation,
  confirming,
  setConfirming,
  projectModal,
  setProjectModal,
  projectName,
  setProjectName,
  moving,
  setMoving,
  targetProject,
  setTargetProject,
  preview,
  setPreview,
}: {
  ws: Workspace;
  sidebarProps: SidebarProps;
  panel: JSX.Element;
  mobileNav: boolean;
  setMobileNav: (open: boolean) => void;
  materials: boolean;
  setMaterials: (open: boolean) => void;
  narrow: boolean;
  library: boolean;
  officePage?: string;
  confirmation: Confirmation | null;
  setConfirmation: (val: Confirmation | null) => void;
  confirming: boolean;
  setConfirming: (val: boolean) => void;
  projectModal: boolean;
  setProjectModal: (open: boolean) => void;
  projectName: string;
  setProjectName: (val: string) => void;
  moving: Chat | null;
  setMoving: (val: Chat | null) => void;
  targetProject: string;
  setTargetProject: (val: string) => void;
  preview: Resource | null;
  setPreview: (val: Resource | null) => void;
}) {
  return (
    <>
      <Modal open={mobileNav} onOpenChange={setMobileNav} title="工作空间" side="left">
        <Sidebar {...sidebarProps} collapsed={false} toggle={() => setMobileNav(false)} />
      </Modal>
      <Modal open={materials && narrow && !library && !officePage} onOpenChange={setMaterials} title="资料与依据" side="right">
        {panel}
      </Modal>
      <Modal
        open={Boolean(confirmation)}
        onOpenChange={(open) => { if (!open && !confirming) setConfirmation(null); }}
        title={confirmation?.title || "确认操作"}
        description={confirmation?.description}
      >
        <div className="ws-dialog-actions">
          <button className="ws-secondary-button" onClick={() => setConfirmation(null)} disabled={confirming}>取消</button>
          <button
            className="ws-danger-button"
            disabled={confirming}
            onClick={async () => {
              if (!confirmation || confirming) return;
              setConfirming(true);
              try {
                if (await ws.act(confirmation.run)) setConfirmation(null);
              } finally {
                setConfirming(false);
              }
            }}
          >
            {confirming ? "正在处理…" : confirmation?.action}
          </button>
        </div>
      </Modal>
      <Modal open={projectModal} onOpenChange={setProjectModal} title="新建项目" description="将同一事项的相关对话归为一组。">
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!projectName.trim()) return;
            if (
              await ws.act(async () => {
                const project = await ws.api.createProject(projectName.trim());
                ws.setProjectFilter(project.id);
              })
            ) {
              setProjectModal(false);
            }
          }}
        >
          <label className="ws-field-label" htmlFor="project-name">项目名称</label>
          <input
            id="project-name"
            className="ws-field"
            placeholder="例如：某轮货损争议"
            value={projectName}
            onChange={(e) => setProjectName(e.target.value)}
            maxLength={80}
            required
          />
          <div className="ws-dialog-actions">
            <button type="button" className="ws-secondary-button" onClick={() => setProjectModal(false)}>取消</button>
            <button className="ws-primary-button" disabled={ws.busy || !projectName.trim()}>
              <Plus size={16} />
              {ws.busy ? "正在创建…" : "创建项目"}
            </button>
          </div>
        </form>
      </Modal>
      <Modal
        open={Boolean(moving)}
        onOpenChange={(open) => { if (!open) setMoving(null); }}
        title="移动到项目"
        description={`为“${moving?.title || "这段对话"}”选择项目分组。`}
      >
        <label htmlFor="target-project" className="ws-field-label">项目</label>
        <select id="target-project" className="ws-field" value={targetProject} onChange={(e) => setTargetProject(e.target.value)}>
          <option value="">不归入项目</option>
          {ws.projects.data?.projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
        <div className="ws-dialog-actions">
          <button className="ws-secondary-button" onClick={() => setMoving(null)}>取消</button>
          <button
            className="ws-primary-button"
            disabled={ws.busy || targetProject === (moving?.project_id || "")}
            onClick={async () => {
              if (
                moving &&
                (await ws.act(async () => {
                  if (targetProject) await ws.api.move(moving.id, targetProject);
                  else if (moving.project_id) await ws.api.move(moving.id, moving.project_id, true);
                }))
              ) {
                setMoving(null);
              }
            }}
          >
            {ws.busy ? "正在移动…" : "确认移动"}
          </button>
        </div>
      </Modal>
      <ResourcePreview ws={ws} resource={preview} close={() => setPreview(null)} />
    </>
  );
}
