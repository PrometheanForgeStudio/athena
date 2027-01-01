"use client"

import * as React from "react"
import { useTranslation } from "react-i18next"
import type { TFunction } from "i18next"
import { PencilIcon, PlusIcon, Share2Icon, Trash2Icon } from "lucide-react"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import { Button } from "@workspace/ui/components/button"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@workspace/ui/components/empty"
import { Skeleton } from "@workspace/ui/components/skeleton"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@workspace/ui/components/table"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@workspace/ui/components/dialog"
import { Separator } from "@workspace/ui/components/separator"
import { Spinner } from "@workspace/ui/components/spinner"
import { toast } from "@workspace/ui/components/toast"
import { useCapability } from "@/components/capabilities-provider"
import {
  ConnectionString,
  serverHost,
} from "@/components/files/connection-string"
import { useHostPassword } from "@/components/host-password-provider"
import {
  canCreateShare,
  passwordFor,
  hostPasswordHeader,
} from "@/components/files/elevation"
import { SmbShareForm } from "@/components/files/smb-share-form"
import { FileSharingNotice, SmbUsers } from "@/components/files/smb-users"
import { RemoveShareDialog } from "@/components/files/remove-share-dialog"
import { ShareCapabilityNotice } from "@/components/files/share-capability-notice"

type SmbShare = Schemas["SmbShareOut"]
type Location = Schemas["LocationOut"]

/** The SMB tab of /files/network: list the shares Athena published and create new ones. */
export function SmbSharesPanel() {
  const { t } = useTranslation("files")
  const capability = useCapability("shares.smb")
  const [shares, setShares] = React.useState<SmbShare[] | null>(null)
  const [locations, setLocations] = React.useState<Location[] | null>(null)
  // `"new"` creates a share, a share edits it, null closes the dialog.
  const [editing, setEditing] = React.useState<SmbShare | "new" | null>(null)
  const { ask, remember, forget } = useHostPassword()
  const [removeId, setRemoveId] = React.useState<number | null>(null)

  const load = React.useCallback(async () => {
    const { data } = await api.GET("/api/shares/smb")
    setShares(data ?? [])
    const { data: locs } = await api.GET("/api/files/locations")
    setLocations(locs ?? [])
  }, [])
  React.useEffect(() => {
    void load()
  }, [load])

  async function removeShare(): Promise<string | null> {
    if (removeId === null) return null
    const pw = await passwordFor(capability, ask, t("network.remove.title"))
    if (pw === undefined) return null
    const { error: err } = await api.DELETE("/api/shares/smb/{share_id}", {
      params: {
        path: { share_id: removeId },
        header: hostPasswordHeader(capability, pw),
      },
    })
    if (err) {
      forget()
      return errorMessage(err)
    }
    if (pw) remember(pw)
    setRemoveId(null)
    await load()
    toast.add({ type: "success", title: t("smb.removed") })
    return null
  }

  const ready = canCreateShare(capability)
  if (shares === null) {
    return <Skeleton className="h-40 w-full" />
  }

  return (
    <div className="flex flex-col gap-4">
      <ShareCapabilityNotice capability={capability} kind="SMB" />
      <FileSharingNotice />

      <div className="flex items-center justify-between">
        <Button onClick={() => setEditing("new")} disabled={!ready}>
          <PlusIcon className="mr-2 size-4 shrink-0" />
          {t("smb.createShare")}
        </Button>
      </div>

      {shares.length === 0 ? (
        <Empty className="border">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Share2Icon />
            </EmptyMedia>
            <EmptyTitle>{t("smb.emptyTitle")}</EmptyTitle>
            <EmptyDescription>{t("smb.emptyDescription")}</EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("smb.columnName")}</TableHead>
                <TableHead className="hidden md:table-cell">
                  {t("smb.columnLocation")}
                </TableHead>
                <TableHead className="hidden lg:table-cell">
                  {t("smb.columnPath")}
                </TableHead>
                <TableHead className="hidden sm:table-cell">
                  {t("smb.columnReadOnly")}
                </TableHead>
                <TableHead className="hidden sm:table-cell">
                  {t("smb.columnGuest")}
                </TableHead>
                <TableHead className="w-0">
                  <span className="sr-only">{t("smb.columnActions")}</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shares.map((share) =>
                renderShareRow(share, setEditing, setRemoveId, t)
              )}
            </TableBody>
          </Table>
        </div>
      )}

      <Dialog
        open={editing !== null}
        onOpenChange={(o) => !o && setEditing(null)}
      >
        <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="truncate">
              {editing === "new" || editing === null
                ? t("smb.dialogTitle")
                : t("smb.editTitle")}
            </DialogTitle>
            <DialogDescription>{t("smb.dialogDescription")}</DialogDescription>
          </DialogHeader>

          <Separator />

          {editing !== null ? (
            <SmbShareForm
              id="smb-share"
              locations={locations}
              share={editing === "new" ? undefined : editing}
              onSaved={() => {
                setEditing(null)
                void load()
              }}
              actions={({ pending }) => (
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
                    {editing === "new" ? t("smb.createShare") : t("smb.save")}
                  </Button>
                </DialogFooter>
              )}
            />
          ) : null}
        </DialogContent>
      </Dialog>
      <SmbUsers onChanged={load} />

      <RemoveShareDialog
        open={removeId !== null}
        description={t("smb.confirmRemove")}
        capability={capability}
        onClose={() => setRemoveId(null)}
        onConfirm={removeShare}
      />
    </div>
  )
}

function renderShareRow(
  share: SmbShare,
  onEdit: (share: SmbShare) => void,
  onRemove: (id: number) => void,
  t: TFunction<"files">
) {
  return (
    <TableRow key={share.id}>
      <TableCell className="max-w-0 min-w-40">
        <div className="truncate font-medium">{share.name}</div>
        <ConnectionString
          value={`\\\\${serverHost()}\\${share.name}`}
          label={t("network.smbAddress")}
        />
        <ConnectionString
          value={`smb://${serverHost()}/${share.name}`}
          label={t("network.macAddress")}
        />
        {share.users.length ? (
          <div className="truncate text-xs text-muted-foreground">
            {share.users.join(", ")}
          </div>
        ) : null}
      </TableCell>
      <TableCell className="hidden md:table-cell">
        <div className="truncate">{share.location_name}</div>
      </TableCell>
      <TableCell className="hidden lg:table-cell">
        <div className="truncate font-mono text-xs text-muted-foreground">
          {share.path}
        </div>
      </TableCell>
      <TableCell className="hidden sm:table-cell">
        {share.read_only ? t("smb.yes") : t("smb.no")}
      </TableCell>
      <TableCell className="hidden sm:table-cell">
        {share.guest_ok ? t("smb.yes") : t("smb.no")}
      </TableCell>
      <TableCell>
        <div className="flex gap-2">
          <Button
            variant="outline"
            size="icon"
            aria-label={t("smb.editShareNamed", { name: share.name })}
            onClick={() => onEdit(share)}
          >
            <PencilIcon className="size-4" />
          </Button>
          <Button
            variant="outline"
            size="icon"
            aria-label={t("smb.removeShare", { name: share.name })}
            onClick={() => onRemove(share.id)}
          >
            <Trash2Icon className="size-4" />
          </Button>
        </div>
      </TableCell>
    </TableRow>
  )
}
