import { Check, ChevronDown, Layers3 } from "lucide-react";
import * as Dropdown from "@radix-ui/react-dropdown-menu";
import type { ModelCatalog, ModelProfile } from "./api/workbench-api";
import { modelSelectState } from "./lib/model-selection";
import "./ModelSelect.css";

export function ModelSelect({
  catalog,
  value,
  onChange,
}: {
  catalog?: ModelCatalog;
  value: string;
  onChange: (profile: ModelProfile) => void;
}) {
  const state = modelSelectState(catalog, value);
  if (state.kind === "loading") return null;
  if (state.kind === "empty") {
    return (
      <span
        className="ws-model-empty"
        role="status"
        title="当前账号可用模型已禁用，或关联模型尚未在管理台启用"
      >
        暂无可用模型
      </span>
    );
  }
  const selected = state.selected;
  return (
    <Dropdown.Root>
      <Dropdown.Trigger asChild>
        <button type="button" className="ws-model-trigger" aria-label={`模型：${selected.label}`}>
          <Layers3 size={15} aria-hidden="true" />
          <span>{selected.label}</span>
          <ChevronDown size={13} className="ws-model-chevron" aria-hidden="true" />
        </button>
      </Dropdown.Trigger>
      <Dropdown.Portal>
        <Dropdown.Content className="ws-menu ws-model-menu" side="top" align="start" sideOffset={8} collisionPadding={12}>
          {catalog?.groups.map((group) => {
            const availableModels = group.models.filter(model => model.available);
            if (!availableModels.length) return null;
            return (
            <Dropdown.Group key={group.family}>
              <Dropdown.Label className="ws-model-group-label">{group.label}</Dropdown.Label>
              {availableModels.map((model) => (
                <Dropdown.Item
                  key={model.profile_id}
                  className="ws-model-option"
                  onSelect={() => onChange(model)}
                >
                  <span className="ws-model-option-copy">
                    <span>{model.label}</span>
                  </span>
                  {model.profile_id === selected.profile_id ? <Check size={14} aria-hidden="true" /> : null}
                </Dropdown.Item>
              ))}
            </Dropdown.Group>
            );
          })}
        </Dropdown.Content>
      </Dropdown.Portal>
    </Dropdown.Root>
  );
}
