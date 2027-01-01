"use client"

import * as React from "react"
import { useTranslation } from "react-i18next"
import { PencilIcon, PlusIcon, Share2Icon, Trash2Icon } from "lucide-react"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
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
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@workspace/ui/components/empty"
import { Separator } from "@workspace/ui/components/separator"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { Spinner } from "@workspace/ui/components/spinner"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@workspace/ui/components/table"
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
import { NfsShareForm } from "@/components/files/nfs-share-form"
import { RemoveShareDialog } from "@/components/files/remove-share-dialog"
import { ShareCapabilityNotice } from "@/components/files/share-capability-notice"

type NfsShare = Schemas["NfsShareOut"]
type Location = Schemas["LocationOut"]

/** The NFS tab of /files/network: list the exports Athena made and create new ones. */
export function NfsSharesPanel() {
  const { t } = useTranslation("files")
  const capability = useCapability("shares.nfs")
  const [shares, setShares] = React.useState<NfsShare[] | null>(null)
  const [locations, setLocations] = React.useState<Location[] | null>(null)
  // `"new"` creates a share, a share edits it, null closes the dialog.
  const [editing, setEditing] = React.useState<NfsShare | "new" | null>(null)
  const { ask, remember, forget } = useHostPassword()
  const [removeId, setRemoveId] = React.useState<number | null>(null)

  const load = React.useCallback(async () => {
    const { data } = await api.GET("/api/shares/nfs")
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
    const { error: err } = await api.DELETE("/api/shares/nfs/{share_id}", {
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
    toast.add({ type: "success", title: t("network.nfs.removed") })
    return null
  }

  const ready = canCreateShare(capability)

  if (shares === null) {
    return <Skeleton className="h-40 w-full" />
  }

  return (
    <div className="flex flex-col gap-4">
      <ShareCapabilityNotice capability={capability} kind="NFS" />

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
            <EmptyTitle>{t("network.nfs.emptyTitle")}</EmptyTitle>
            <EmptyDescription>
              {t("network.nfs.emptyDescription")}
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("network.nfs.columnMountFrom")}</TableHead>
                <TableHead className="hidden md:table-cell">
                  {t("smb.columnLocation")}
                </TableHead>
                <TableHead className="hidden lg:table-cell">
                  {t("network.nfs.columnClients")}
                </TableHead>
                <TableHead className="hidden sm:table-cell">
                  {t("smb.columnReadOnly")}
                </TableHead>
                <TableHead className="w-0">
                  <span className="sr-only">{t("smb.columnActions")}</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shares.map((share) => (
                <TableRow key={share.id}>
                  <TableCell className="max-w-0 min-w-40">
                    <ConnectionString
                      value={`${serverHost()}:${share.path}`}
                      label={t("network.nfs.address")}
                    />
                  </TableCell>
                  <TableCell className="hidden md:table-cell">
                    <div className="truncate">{share.location_name}</div>
                  </TableCell>
                  <TableCell className="hidden lg:table-cell">
                    <div className="truncate font-mono text-xs text-muted-foreground">
                      {share.clients.join(", ")}
                    </div>
                  </TableCell>
                  <TableCell className="hidden sm:table-cell">
                    {share.read_only ? t("smb.yes") : t("smb.no")}
                  </TableCell>
                  <TableCell>
                    <div className="flex gap-2">
                      <Button
                        variant="outline"
                        size="icon"
                        aria-label={t("network.nfs.editShareNamed", {
                          name: share.location_name,
                        })}
                        onClick={() => setEditing(share)}
                      >
                        <PencilIcon className="size-4" />
                      </Button>
                      <Button
                        variant="outline"
                        size="icon"
                        aria-label={t("network.nfs.removeShare", {
                          name: share.location_name,
                        })}
                        onClick={() => setRemoveId(share.id)}
                      >
                        <Trash2Icon className="size-4" />
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              ))}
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
                ? t("network.nfs.dialogTitle")
                : t("network.nfs.editTitle")}
            </DialogTitle>
            <DialogDescription>
              {t("network.nfs.dialogDescription")}
            </DialogDescription>
          </DialogHeader>

          <Separator />

          {editing !== null ? (
            <NfsShareForm
              id="nfs-share"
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
      <RemoveShareDialog
        open={removeId !== null}
        description={t("network.nfs.confirmRemove")}
        capability={capability}
        onClose={() => setRemoveId(null)}
        onConfirm={removeShare}
      />
    </div>
  )
}
