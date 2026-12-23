"use server";

import { revalidatePath } from "next/cache";

import * as api from "@/lib/api";
import { getBrowsingSessionId } from "@/lib/browsingSession";
import { REMOVAL_REASONS } from "@/lib/comments";
import { getSession } from "@/lib/session";

async function adminAuthOrNull() {
  const session = await getSession();
  if (!session) return null;
  // The route itself re-checks the role server-side (get_admin_session) -
  // this action does not need to duplicate that check to be safe, only to
  // avoid calling out with no token at all.
  return { accessToken: session.accessToken, sessionId: await getBrowsingSessionId() };
}

export async function takedownArticleAction(formData: FormData): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  const articleId = Number(formData.get("articleId"));
  const reason = String(formData.get("reason") ?? "");
  await api.takedownArticle(auth, articleId, reason);
  revalidatePath("/admin/articles");
}

export async function restoreArticleAction(articleId: number): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  await api.restoreArticle(auth, articleId);
  revalidatePath("/admin/articles");
}

export async function decideCommentAction(
  commentId: number,
  decision: api.CommentDecision,
  formData: FormData,
): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  const reason = REMOVAL_REASONS.find((known) => known === formData.get("reason")) ?? null;
  await api.decideComment(auth, commentId, decision, reason);
  revalidatePath("/admin/comments");
}

export async function unblockAuthorAction(authorId: string): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  await api.unblockAuthor(auth, authorId);
  revalidatePath("/admin/comments");
}

export async function setUserRoleAction(formData: FormData): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  const userId = String(formData.get("userId"));
  const role = String(formData.get("role"));
  await api.setUserRole(auth, userId, role);
  revalidatePath("/admin/users");
}

export async function setSourceRoleAction(formData: FormData): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  const sourceId = Number(formData.get("sourceId"));
  const raw = String(formData.get("role") ?? "");
  await api.setSourceRole(auth, sourceId, raw === "" ? null : raw);
  revalidatePath("/admin/sources");
}

export async function createInviteAction(formData: FormData): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  const note = String(formData.get("note") ?? "");
  const maxUses = Number(formData.get("maxUses") ?? 1);
  await api.createInvite(auth, { note, maxUses });
  revalidatePath("/admin/invites");
}

export async function setArticleTopicsAction(articleId: number, formData: FormData): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  const topicIds = formData.getAll("topicIds").map(String);
  const primaryTopicId = String(formData.get("primaryTopicId") ?? "");
  await api.setArticleTopics(auth, articleId, { topicIds, primaryTopicId });
  revalidatePath(`/admin/articles/${articleId}/topics`);
}

export async function createFeatureFlagAction(formData: FormData): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  const key = String(formData.get("key") ?? "");
  const description = String(formData.get("description") ?? "");
  await api.createFeatureFlag(auth, { key, description, enabled: false });
  revalidatePath("/admin/flags");
}

export async function setFeatureFlagAction(key: string, enabled: boolean): Promise<void> {
  const auth = await adminAuthOrNull();
  if (!auth) return;
  await api.setFeatureFlag(auth, key, enabled);
  revalidatePath("/admin/flags");
}
