"use client"

import * as React from "react"
import { useTranslation } from "react-i18next"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@workspace/ui/components/field"
import { Checkbox } from "@workspace/ui/components/checkbox"
import { Input } from "@workspace/ui/components/input"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@workspace/ui/components/select"
import { Switch } from "@workspace/ui/components/switch"
import { toast } from "@workspace/ui/components/toast"
import { useCapability } from "@/components/capabilities-provider"
import { serverHost } from "@/components/files/connection-string"
import { useHostPassword } from "@/components/host-password-provider"
import {
  ElevationHint,
  passwordFor,
  hostPasswordHeader,
} from "@/components/files/elevation"
import { useSmbHost, useSmbUsers } from "@/components/files/smb-users"

type Location = Schemas["LocationOut"]

/** The form that publishes a file location over SMB, or edits a `share`. Used by the
 * Network shares page and by the file explorer's Share dialog (`fixedLocation` skips the
 * folder picker). `actions` renders the buttons inside the form. */
export function SmbShareForm({
  id,
  locations,
  fixedLocation,
  folder = "",
  defaultName,
  share,
  onSaved,
  actions,
}: {
  id: string
  locations: Location[] | null
  fixedLocation?: number
  /** A folder inside `fixedLocation` to share, instead of the whole location. */
  folder?: string
  defaultName?: string
  /** The share to edit; without it the form creates one. */
  share?: Schemas["SmbShareOut"]
  onSaved: () => void
  actions: (state: { pending: boolean }) => React.ReactNode
}) {
  const { t } = useTranslation("files")
  const capability = useCapability("shares.smb")
  const [pending, setPending] = React.useState(false)
  const [picked, setPicked] = React.useState<number | null>(null)
  const [name, setName] = React.useState(share?.name ?? defaultName ?? "")
  const [readOnly, setReadOnly] = React.useState(share?.read_only ?? false)
  const [guestOk, setGuestOk] = React.useState(share?.guest_ok ?? false)
  const [users, setUsers] = React.useState<string[]>(share?.users ?? [])
  const host = useSmbHost()
  const { users: sambaUsers } = useSmbUsers(host?.manages_users)
  const { ask, remember, forget } = useHostPassword()
  const [formError, setFormError] = React.useState<string | null>(null)
  const locationId = share?.location_id ?? fixedLocation ?? picked

  const locationItems = React.useMemo(
    () => (locations ?? []).map((loc) => ({ value: loc.id, label: loc.name })),
    [locations]
  )
  // Windows can't share to guests from here (the server refuses it).
  const canGuest = capability?.provider !== "smbshare"

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    setFormError(null)
    if (locationId === null) {
      setFormError(t("network.pickFolder"))
      return
    }
    if (name.trim() === "") {
      setFormError(t("network.nameRequired"))
      return
    }
    const password = await passwordFor(
      capability,
      ask,
      t(share ? "smb.editShare" : "smb.createShare")
    )
    if (password === undefined) return
    setPending(true)
    const header = hostPasswordHeader(capability, password)
    const body = {
      name,
      read_only: readOnly,
      guest_ok: guestOk,
      users: guestOk ? [] : users,
    }
    const { data, error: err } = share
      ? await api.PUT("/api/shares/smb/{share_id}", {
          body,
          params: { path: { share_id: share.id }, header },
        })
      : await api.POST("/api/shares/smb", {
          body: { ...body, location: locationId, folder },
          params: { header },
        })
    setPending(false)
    if (!data) {
      forget()
      setFormError(errorMessage(err))
      return
    }
    if (password) remember(password)
    if (!share) {
      setName(defaultName ?? "")
      setReadOnly(false)
      setGuestOk(false)
      setUsers([])
    }
    toast.add({
      type: "success",
      title: t(share ? "smb.updated" : "smb.created"),
      description: `\\\\${serverHost()}\\${data.name}`,
    })
    onSaved()
  }

  return (
    <form id={id} onSubmit={submit} className="flex flex-col gap-4">
      <FieldGroup>
        {fixedLocation === undefined && !share ? (
          <Field>
            <FieldLabel htmlFor={`${id}-location`}>
              {t("smb.folderToShare")}
            </FieldLabel>
            <FieldDescription>{t("smb.folderHint")}</FieldDescription>
            <Select
              items={locationItems}
              value={locationId}
              onValueChange={(v) => v !== null && setPicked(v)}
              disabled={pending || locations === null}
            >
              <SelectTrigger id={`${id}-location`} className="w-full">
                <SelectValue placeholder={t("smb.selectLocation")} />
              </SelectTrigger>
              <SelectContent>
                <SelectGroup>
                  {locationItems.map((item) => (
                    <SelectItem key={item.value} value={item.value}>
                      {item.label}
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
          </Field>
        ) : null}
        <Field>
          <FieldLabel htmlFor={`${id}-name`}>{t("smb.shareName")}</FieldLabel>
          <FieldDescription>{t("smb.shareNameHint")}</FieldDescription>
          <Input
            id={`${id}-name`}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={t("smb.shareNamePlaceholder")}
            maxLength={63}
            disabled={pending}
          />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field orientation="horizontal">
            <FieldContent>
              <FieldLabel htmlFor={`${id}-read-only`}>
                {t("smb.readOnly")}
              </FieldLabel>
              <FieldDescription>{t("smb.readOnlyHint")}</FieldDescription>
              <Switch
                id={`${id}-read-only`}
                checked={readOnly}
                onCheckedChange={setReadOnly}
                disabled={pending}
              />
            </FieldContent>
          </Field>
          {canGuest ? (
            <Field orientation="horizontal">
              <FieldContent>
                <FieldLabel htmlFor={`${id}-guest-ok`}>
                  {t("smb.guestOk")}
                </FieldLabel>
                <FieldDescription>{t("smb.guestOkHint")}</FieldDescription>
                <Switch
                  id={`${id}-guest-ok`}
                  checked={guestOk}
                  onCheckedChange={setGuestOk}
                  disabled={pending}
                />
              </FieldContent>
            </Field>
          ) : null}
        </div>
        {host?.manages_users && !guestOk ? (
          <Field>
            <FieldLabel>{t("smb.users.whoMayConnect")}</FieldLabel>
            <FieldDescription>
              {sambaUsers?.length
                ? t("smb.users.whoMayConnectHint")
                : t("smb.users.noneYet")}
            </FieldDescription>
            {sambaUsers?.map((user) => (
              <Field key={user.username} orientation="horizontal">
                <Checkbox
                  id={`${id}-user-${user.username}`}
                  checked={users.includes(user.username)}
                  onCheckedChange={(checked) =>
                    setUsers((current) =>
                      checked
                        ? [...current, user.username]
                        : current.filter((u) => u !== user.username)
                    )
                  }
                  disabled={pending}
                />
                <FieldLabel htmlFor={`${id}-user-${user.username}`}>
                  {user.username}
                </FieldLabel>
              </Field>
            ))}
          </Field>
        ) : null}
        <ElevationHint capability={capability} />
        {formError ? <FieldError>{formError}</FieldError> : null}
      </FieldGroup>
      {actions({ pending })}
    </form>
  )
}
