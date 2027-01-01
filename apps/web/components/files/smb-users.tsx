"use client"

import * as React from "react"
import { useTranslation } from "react-i18next"
import { KeyRoundIcon, PlusIcon, Trash2Icon } from "lucide-react"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import {
  Alert,
  AlertDescription,
  AlertTitle,
} from "@workspace/ui/components/alert"
import { Button } from "@workspace/ui/components/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@workspace/ui/components/dialog"
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@workspace/ui/components/field"
import { Input } from "@workspace/ui/components/input"
import { Spinner } from "@workspace/ui/components/spinner"
import { toast } from "@workspace/ui/components/toast"
import { useCapability } from "@/components/capabilities-provider"
import {
  canCreateShare,
  hostPasswordHeader,
  passwordFor,
} from "@/components/files/elevation"
import { RemoveShareDialog } from "@/components/files/remove-share-dialog"
import { useHostPassword } from "@/components/host-password-provider"

type SmbUser = Schemas["SmbUserOut"]
const MIN_PASSWORD = 8

/** What SMB can do on this computer; null until known, or when SMB isn't available. */
export function useSmbHost() {
  const [host, setHost] = React.useState<Schemas["SmbHostOut"] | null>(null)
  React.useEffect(() => {
    void api
      .GET("/api/shares/smb/host")
      .then(({ data }) => setHost(data ?? null))
  }, [])
  return host
}

export function useSmbUsers(enabled: boolean | undefined) {
  const [users, setUsers] = React.useState<SmbUser[] | null>(null)
  const load = React.useCallback(async () => {
    if (!enabled) return
    const { data } = await api.GET("/api/shares/smb/users")
    setUsers(data ?? [])
  }, [enabled])
  React.useEffect(() => {
    void load()
  }, [load])
  return { users, load }
}

/** macOS only: shares are published but unreachable while File Sharing is off. */
export function FileSharingNotice() {
  const { t } = useTranslation("files")
  const host = useSmbHost()
  if (!host?.file_sharing_off) return null
  return (
    <Alert>
      <AlertTitle>{t("smb.fileSharingOffTitle")}</AlertTitle>
      <AlertDescription>{t("smb.fileSharingOff")}</AlertDescription>
    </Alert>
  )
}

/** The Samba users list on the SMB tab (Linux). `onChanged` reloads the shares, which
 * lose a removed user. */
export function SmbUsers({ onChanged }: { onChanged: () => void }) {
  const { t } = useTranslation("files")
  const capability = useCapability("shares.smb")
  const host = useSmbHost()
  const { users, load } = useSmbUsers(host?.manages_users)
  const { ask, remember, forget } = useHostPassword()
  // `"new"` adds a user, a user changes its password.
  const [editing, setEditing] = React.useState<SmbUser | "new" | null>(null)
  const [removing, setRemoving] = React.useState<SmbUser | null>(null)
  const [username, setUsername] = React.useState("")
  const [password, setPassword] = React.useState("")
  const [pending, setPending] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)

  if (!host?.manages_users) return null

  function open(next: SmbUser | "new") {
    setUsername("")
    setPassword("")
    setError(null)
    setEditing(next)
  }

  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (editing === null) return
    setError(null)
    const reason = t(
      editing === "new" ? "smb.users.add" : "smb.users.changePassword"
    )
    const hostPassword = await passwordFor(capability, ask, reason)
    if (hostPassword === undefined) return
    setPending(true)
    const header = hostPasswordHeader(capability, hostPassword)
    const { response, error: err } =
      editing === "new"
        ? await api.POST("/api/shares/smb/users", {
            body: { username, password },
            params: { header },
          })
        : await api.PUT("/api/shares/smb/users/{username}", {
            body: { password },
            params: { path: { username: editing.username }, header },
          })
    setPending(false)
    if (!response.ok) {
      forget()
      setError(errorMessage(err))
      return
    }
    if (hostPassword) remember(hostPassword)
    toast.add({
      type: "success",
      title: t(editing === "new" ? "smb.users.added" : "smb.users.saved"),
    })
    setEditing(null)
    await load()
  }

  async function remove(): Promise<string | null> {
    if (removing === null) return null
    const pw = await passwordFor(capability, ask, t("smb.users.removeTitle"))
    if (pw === undefined) return null
    const { error: err } = await api.DELETE(
      "/api/shares/smb/users/{username}",
      {
        params: {
          path: { username: removing.username },
          header: hostPasswordHeader(capability, pw),
        },
      }
    )
    if (err) {
      forget()
      return errorMessage(err)
    }
    if (pw) remember(pw)
    setRemoving(null)
    toast.add({ type: "success", title: t("smb.users.removed") })
    await load()
    onChanged()
    return null
  }

  return (
    <section className="flex flex-col gap-3 rounded-lg border p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h2 className="font-medium">{t("smb.users.title")}</h2>
          <p className="text-sm text-muted-foreground">
            {t("smb.users.description")}
          </p>
        </div>
        <Button
          variant="outline"
          onClick={() => open("new")}
          disabled={!canCreateShare(capability)}
        >
          <PlusIcon className="mr-2 size-4 shrink-0" />
          {t("smb.users.add")}
        </Button>
      </div>
      {users?.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("smb.users.empty")}</p>
      ) : null}
      <ul className="flex flex-col divide-y">
        {users?.map((user) => (
          <li
            key={user.username}
            className="flex items-center justify-between gap-2 py-2"
          >
            <span className="truncate">{user.username}</span>
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="icon"
                aria-label={t("smb.users.changePasswordFor", {
                  name: user.username,
                })}
                onClick={() => open(user)}
              >
                <KeyRoundIcon className="size-4" />
              </Button>
              <Button
                variant="outline"
                size="icon"
                aria-label={t("smb.users.removeNamed", { name: user.username })}
                onClick={() => setRemoving(user)}
              >
                <Trash2Icon className="size-4" />
              </Button>
            </div>
          </li>
        ))}
      </ul>

      <Dialog
        open={editing !== null}
        onOpenChange={(o) => !o && setEditing(null)}
      >
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>
              {editing === "new" || editing === null
                ? t("smb.users.add")
                : t("smb.users.changePasswordFor", { name: editing.username })}
            </DialogTitle>
            <DialogDescription>
              {editing === "new"
                ? t("smb.users.addDescription")
                : t("smb.users.description")}
            </DialogDescription>
          </DialogHeader>
          <form className="flex flex-col gap-4" onSubmit={save}>
            <FieldGroup>
              {editing === "new" ? (
                <Field>
                  <FieldLabel htmlFor="smb-user-name">
                    {t("smb.users.username")}
                  </FieldLabel>
                  <FieldDescription>
                    {t("smb.users.usernameHint")}
                  </FieldDescription>
                  <Input
                    id="smb-user-name"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    autoComplete="off"
                    pattern="[a-z_][a-z0-9_\\-]{0,31}"
                    maxLength={32}
                    required
                    disabled={pending}
                  />
                </Field>
              ) : null}
              <Field>
                <FieldLabel htmlFor="smb-user-password">
                  {t("smb.users.password")}
                </FieldLabel>
                <FieldDescription>
                  {t("smb.users.passwordHint", { count: MIN_PASSWORD })}
                </FieldDescription>
                <Input
                  id="smb-user-password"
                  type="password"
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  minLength={MIN_PASSWORD}
                  maxLength={127}
                  required
                  disabled={pending}
                />
              </Field>
              {error ? <FieldError>{error}</FieldError> : null}
            </FieldGroup>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setEditing(null)}
                disabled={pending}
              >
                {t("smb.cancel")}
              </Button>
              <Button type="submit" disabled={pending}>
                {pending ? <Spinner /> : null}
                {t("smb.save")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <RemoveShareDialog
        open={removing !== null}
        title={t("smb.users.removeTitle")}
        description={t(
          removing?.created_account
            ? "smb.users.removeCreated"
            : "smb.users.removeExisting",
          { name: removing?.username ?? "" }
        )}
        capability={capability}
        onClose={() => setRemoving(null)}
        onConfirm={remove}
      />
    </section>
  )
}
