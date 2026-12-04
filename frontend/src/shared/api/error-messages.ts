/**
 * 统一错误码到简洁中文提示的映射表（跨 auth / workbench / maritime / admin）。
 */

export const ERROR_MESSAGES: Record<string, string> = {
  // 认证与账号
  email_invalid: "请填写有效的邮箱地址。",
  password_length_invalid: "密码需要至少 12 个字符。",
  account_email_exists: "这个邮箱已经注册，可以直接登录。",
  email_not_registered: "这个邮箱还没有注册账户。",
  admin_required: "这个入口只对管理员开放。",
  authentication_failed: "邮箱或密码不正确，请核对后重试。",
  account_disabled: "这个账户已被停用，请联系管理员。",
  authentication_required: "登录状态已失效，请重新登录。",
  verification_purpose_invalid: "验证码用途无效，请刷新页面后重试。",
  verification_cooldown: "发送太频繁，请等待 60 秒后再试。",
  verification_rate_limited: "请求验证码过于频繁，请稍后再试。",
  auth_rate_limited: "尝试次数过多，请 10 分钟后再试。",
  verification_code_invalid: "验证码不正确，请核对后重试。",
  verification_code_expired: "验证码已过期，请重新发送。",
  verification_code_exhausted: "验证码错误次数过多，请重新获取。",
  captcha_required: "请先完成滑块安全验证。",
  captcha_invalid: "安全验证未通过，请重新滑动。",
  email_provider_unconfigured: "系统发信服务尚未配置，请联系管理员。",
  email_send_failed: "验证邮件发送失败，请稍后重试或联系管理员。",
  password_reset_disabled: "管理员暂未开放自助找回密码功能。",
  bootstrap_admin_protected: "引导管理员账号受保护，不能在此禁用、降权或删除。",
  display_name_too_long: "称呼不能超过 80 个字符。",
  command_trigger_invalid: "指令代号只能使用小写字母、数字、- 或 _（1-32位）。",
  command_trigger_exists: "这个指令代号已经存在了，请换一个名字。",
  command_title_invalid: "请填写 80 字以内的指令标题。",
  command_content_invalid: "指令正文不能为空，且不超过 4000 字。",
  memory_text_too_long: "个人记忆内容不能超过 1200 字。",
  validation_failed: "填写的内容有误，请检查长度后再试。",

  // 模型与工作台
  model_not_permitted: "当前账户不能使用所选模型，请切换其他模型。",
  model_profile_unavailable: "所选模型暂时不可用，请更换模型。",
  model_profile_invalid: "所选模型不存在，请重新选择。",
  model_connectivity_unverified: "模型需先通过连通性探测，才能设为启用或默认。",
  default_model_required_first: "请先将其他可用模型设为默认，再取消或停用当前默认模型。",
  thinking_mode_unsupported: "这个模型不支持所选的思考档位。",
  skill_not_permitted: "当前账户不能使用该技能。",
  skill_upload_forbidden: "当前账号未开通自定义技能上传权限。",
  conversation_has_active_runs: "对话仍有任务运行中，请先停止或等待结束。",
  conversation_mode_immutable: "会话模式创建后不可更改；请新建对应模式的会话。",
  material_cursor_expired_or_invalid: "资料内容已更新，请重新打开预览。",
  material_filename_invalid: "文件名不符合要求，请改名后上传。",
  material_unavailable: "这份资料暂时不可用。",
  material_type_unsupported: "这种文件暂不支持预览。",
  material_quota_exceeded: "个人资料空间已满，请删除不需要的旧附件后重试。",
  storage_space_low: "服务器存储空间紧张，暂无法上传，请联系管理员。",
  opensearch_unavailable: "检索服务暂未就绪，请稍后重试。",
  law_search_unavailable: "法规检索索引尚未就绪，请稍后重试。",
  case_search_unavailable: "案例检索索引尚未就绪，请稍后重试。",
  paper_search_unavailable: "论文检索索引尚未就绪，请稍后重试。",

  // 网络与通用
  invalid_response: "服务返回信息不完整，请稍后重试。",
  timeout: "请求超时，请稍后重试。",
  network: "暂时无法连接舟序服务，请检查网络或稍后重试。",
  unavailable: "舟序服务暂时不可用，请稍后重试。",
};

export function resolveErrorMessage(code: string | undefined | null, fallback?: string, status = 0): string {
  if (code && ERROR_MESSAGES[code]) return ERROR_MESSAGES[code];
  if (code && code.startsWith("material_status_")) return "这份资料当前状态不支持该操作。";
  if (code && code.startsWith("paper_")) return status === 409 ? "论文版本或位置已变更，请重新检索后打开。" : "暂时无法读取论文原文，请稍后重试。";
  if (fallback && fallback.trim()) return fallback;
  if (status === 401) return ERROR_MESSAGES.authentication_required;
  if (status === 403) return "当前账户无权执行此操作。";
  if (status === 404) return "目标内容不存在或已被移除。";
  if (status === 409) return "当前状态不允许执行此操作。";
  if (status === 413) return "文件大小超出当前限制。";
  if (status === 422) return "填写的参数不合法，请核对后重试。";
  if (status >= 500) return ERROR_MESSAGES.unavailable;
  return "操作未完成，请核对后重试。";
}
