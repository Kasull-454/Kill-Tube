import { inject, Injectable } from '@angular/core';
import { HttpClient, HttpErrorResponse, HttpEvent, HttpEventType } from '@angular/common/http';
import { Observable, of, Subject } from 'rxjs';
import { catchError, finalize, tap } from 'rxjs/operators';
import { MeTubeSocket } from './metube-socket.service';
import { Download, FormatCatalog, Status, State } from '../interfaces';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';

// Maximum number of /add or /retry requests to have in flight at once when
// queuing many items (batch import, picked playlist entries, Retry failed).
// Each one is a yt-dlp metadata extraction on the server, which must not be
// hit with hundreds at a time when a list is long.
export const ADD_REQUEST_CONCURRENCY = 4;

export interface AddDownloadPayload {
  url: string;
  downloadType: string;
  codec: string;
  quality: string;
  format: string;
  folder: string;
  customNamePrefix: string;
  playlistItemLimit: number;
  autoStart: boolean;
  splitByChapters: boolean;
  sponsorblock: boolean;
  audioTags: string;
  chapterTemplate: string;
  subtitleLanguage: string;
  subtitleMode: string;
  ytdlOptionsPresets: string[];
  ytdlOptionsOverrides: string;
  clipStart?: string;
  clipEnd?: string;
  videoPassword?: string;
}

export interface BrowsePayload {
  url: string;
  playlistItemLimit: number;
  ytdlOptionsPresets: string[];
  ytdlOptionsOverrides: string;
}

export interface BrowseEntry {
  url: string;
  title: string;
  duration: number | null;
}

export interface BrowseResult extends Status {
  title?: string;
  entries?: BrowseEntry[];
}

export interface UploadResult {
  source: string;
  destination?: string;
  sorted?: boolean;
  status: 'ok' | 'exists' | 'skipped' | 'error';
  msg?: string;
  size?: number;
}

export interface LibraryScanResult {
  status: string;
  msg?: string;
  dry_run?: boolean;
  videos?: number;
  added?: number;
  updated?: number;
  moved?: number;
  moves?: { from: string; to: string }[];
  problems?: { path: string; msg: string }[];
}

/** A transfer from this device to the server, shown in the Downloading /
 * Uploading table while it runs. Speed is bytes per second, eta seconds. */
export interface UploadRow {
  id: string;
  title: string;
  files: number;
  percent: number;
  speed: number | null;
  eta: number | null;
  // 'saving' once every byte is sent and the server is placing the files.
  status: 'uploading' | 'saving';
}

export interface UploadResponse {
  status: 'ok' | 'partial' | 'error';
  saved?: number;
  msg?: string;
  results?: UploadResult[];
}

@Injectable({
  providedIn: 'root'
})
export class DownloadsService {
  private http = inject(HttpClient);
  private socket = inject(MeTubeSocket);
  loading = true;
  queue = new Map<string, Download>();
  done = new Map<string, Download>();
  queueChanged = new Subject<void>();
  uploads = new Map<string, UploadRow>();
  uploadsChanged = new Subject<void>();
  private uploadCounter = 0;
  doneChanged = new Subject<void>();
  ytdlOptionsChanged = new Subject<Record<string, unknown>>();
  configurationChanged = new Subject<Record<string, unknown>>();
  formatsChanged = new Subject<FormatCatalog>();
  updated = new Subject<void>();

  configuration: Record<string, unknown> = {};
  // The download options the server offers; null until it sends them.
  formats: FormatCatalog | null = null;
  customDirs: Record<string, string[]> = {};

  constructor() {
    this.socket.fromEvent('all')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      this.loading = false;
      const data: [[[string, Download]], [[string, Download]]] = JSON.parse(strdata);
      this.queue.clear();
      data[0].forEach(entry => this.queue.set(...entry));
      this.done.clear();
      data[1].forEach(entry => this.done.set(...entry));
      this.queueChanged.next();
      this.doneChanged.next();
    });
    this.socket.fromEvent('added')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data: Download = JSON.parse(strdata);
      this.queue.set(data.url, data);
      this.queueChanged.next();
    });
    this.socket.fromEvent('updated')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data: Download = JSON.parse(strdata);
      const dl: Download | undefined  = this.queue.get(data.url);
      // An 'added' event always precedes legitimate updates. If the row is
      // gone (canceled/completed already processed), this update is stale —
      // applying it would resurrect a ghost row until the next full refresh.
      if (!dl) {
        return;
      }
      data.checked = !!dl.checked;
      data.deleting = !!dl.deleting;
      this.queue.set(data.url, data);
      this.updated.next();
    });
    this.socket.fromEvent('tags_updated')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const items: { id: string; tags: string[] }[] = JSON.parse(strdata);
      let changed = false;
      for (const item of items) {
        const dl = this.done.get(item.id);
        if (dl) {
          // A new object, so OnPush rows that track by reference re-render.
          this.done.set(item.id, { ...dl, tags: item.tags });
          changed = true;
        }
      }
      if (changed) {
        this.doneChanged.next();
      }
    });

    this.socket.fromEvent('completed')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data: Download = JSON.parse(strdata);
      this.queue.delete(data.url);
      this.done.set(data.url, data);
      this.queueChanged.next();
      this.doneChanged.next();
    });
    this.socket.fromEvent('canceled')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data: string = JSON.parse(strdata);
      this.queue.delete(data);
      this.queueChanged.next();
    });
    this.socket.fromEvent('cleared')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data: string = JSON.parse(strdata);
      this.done.delete(data);
      this.doneChanged.next();
    });
    this.socket.fromEvent('formats')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data: FormatCatalog = JSON.parse(strdata);
      this.formats = data;
      this.formatsChanged.next(data);
    });
    this.socket.fromEvent('configuration')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data = JSON.parse(strdata);
      console.debug("got configuration:", data);
      this.configuration = data;
      this.configurationChanged.next(data);
    });
    this.socket.fromEvent('custom_dirs')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data = JSON.parse(strdata);
      console.debug("got custom_dirs:", data);
      this.customDirs = data;
    });
    this.socket.fromEvent('ytdl_options_changed')
    .pipe(takeUntilDestroyed())
    .subscribe((strdata: string) => {
      const data = JSON.parse(strdata);
      this.ytdlOptionsChanged.next(data);
    });
  }

  handleHTTPError(error: HttpErrorResponse) {
    const msg = error.error instanceof ErrorEvent
      ? error.error.message
      : (typeof error.error === 'string'
          ? error.error
          : (error.error?.msg || error.message || 'Request failed'));
    return of({ status: 'error', msg });
  }

  public add(payload: AddDownloadPayload) {
    const body: Record<string, unknown> = {
      url: payload.url,
      download_type: payload.downloadType,
      codec: payload.codec,
      quality: payload.quality,
      format: payload.format,
      folder: payload.folder,
      custom_name_prefix: payload.customNamePrefix,
      playlist_item_limit: payload.playlistItemLimit,
      auto_start: payload.autoStart,
      split_by_chapters: payload.splitByChapters,
      sponsorblock: payload.sponsorblock,
      audio_tags: payload.audioTags,
      chapter_template: payload.chapterTemplate,
      subtitle_language: payload.subtitleLanguage,
      subtitle_mode: payload.subtitleMode,
      ytdl_options_presets: payload.ytdlOptionsPresets,
      ytdl_options_overrides: payload.ytdlOptionsOverrides,
    };
    const cs = payload.clipStart?.trim();
    const ce = payload.clipEnd?.trim();
    if (cs) body['clip_start'] = cs;
    if (ce) body['clip_end'] = ce;
    if (payload.videoPassword) body['video_password'] = payload.videoPassword;
    return this.http.post<Status>('add', body).pipe(
      catchError(this.handleHTTPError)
    );
  }

  public browse(payload: BrowsePayload): Observable<BrowseResult> {
    return this.http.post<BrowseResult>('browse', {
      url: payload.url,
      playlist_item_limit: payload.playlistItemLimit,
      ytdl_options_presets: payload.ytdlOptionsPresets,
      ytdl_options_overrides: payload.ytdlOptionsOverrides,
    }).pipe(
      catchError(this.handleHTTPError)
    );
  }

  public getPresets() {
    return this.http.get<{ presets: string[] }>('presets').pipe(
      catchError(() => of({ presets: [] }))
    );
  }

  public retry(id: string) {
    return this.http.post<Status>('retry', { id: id }).pipe(
      catchError(this.handleHTTPError)
    );
  }

  public startById(ids: string[]) {
    return this.http.post<Status>('start', {ids: ids}).pipe(
      catchError(this.handleHTTPError)
    );
  }

  public delById(where: State, ids: string[], deleteFiles?: boolean) {
    const map = this[where];
    if (map) {
      for (const id of ids) {
        const obj = map.get(id);
        if (obj) {
          obj.deleting = true;
        }
      }
    }
    const body: Record<string, unknown> = {where: where, ids: ids};
    if (deleteFiles !== undefined) {
      body['delete_files'] = deleteFiles;
    }
    return this.http.post<Status>('delete', body).pipe(
      catchError((err: HttpErrorResponse) => {
        // Request failed — the rows would otherwise stay disabled forever
        // with no way to retry, since nothing ever clears `deleting`.
        if (map) {
          for (const id of ids) {
            const obj = map.get(id);
            if (obj) {
              obj.deleting = false;
            }
          }
        }
        (where === 'queue' ? this.queueChanged : this.doneChanged).next();
        return this.handleHTTPError(err);
      })
    );
  }

  public startByFilter(where: State, filter: (dl: Download) => boolean) {
    const ids: string[] = [];
    this[where].forEach((dl: Download) => { if (filter(dl)) ids.push(dl.url) });
    return this.startById(ids);
  }

  public cancelAdd() {
    return this.http.post<Status>('cancel-add', {}).pipe(
      catchError(this.handleHTTPError)
    );
  }

  uploadCookies(file: File) {
    const formData = new FormData();
    formData.append('cookies', file);
    return this.http.post<{ status: string; msg?: string }>('upload-cookies', formData).pipe(
      catchError(this.handleHTTPError)
    );
  }

  /**
   * Upload files (or a whole folder) to the server, which sorts names like
   * "<creator>.<ID>.<ext>" into "<creator>/<ID>.<ext>". Each file is preceded
   * by a "path" field carrying its relative path inside a picked folder.
   */
  uploadFiles(files: File[], overwrite = false): Observable<HttpEvent<UploadResponse>> {
    const formData = new FormData();
    if (overwrite) {
      formData.append('overwrite', 'true');
    }
    for (const file of files) {
      formData.append('path', file.webkitRelativePath || file.name);
      formData.append('files', file, file.name);
    }
    const row: UploadRow = {
      id: `upload-${++this.uploadCounter}`,
      title: files.length === 1 ? files[0].name : `${files.length} files: ${files[0].name}, …`,
      files: files.length,
      percent: 0,
      speed: null,
      eta: null,
      status: 'uploading',
    };
    const started = Date.now();
    this.uploads.set(row.id, row);
    this.uploadsChanged.next();
    return this.http.post<UploadResponse>('upload', formData, {
      reportProgress: true,
      observe: 'events',
    }).pipe(
      tap((event) => {
        if (event.type !== HttpEventType.UploadProgress || !event.total) return;
        const seconds = (Date.now() - started) / 1000;
        row.percent = Math.round((100 * event.loaded) / event.total);
        row.speed = seconds > 0 ? event.loaded / seconds : null;
        row.eta = row.speed ? (event.total - event.loaded) / row.speed : null;
        if (event.loaded >= event.total) {
          row.status = 'saving';
          row.eta = null;
        }
        this.uploadsChanged.next();
      }),
      finalize(() => {
        this.uploads.delete(row.id);
        this.uploadsChanged.next();
      }),
    );
  }

  /** Index the videos already in the download folder; optionally move them
   * to the output template layout, or only preview the moves. */
  scanLibrary(rename: boolean, dryRun: boolean) {
    return this.http.post<LibraryScanResult>('library/scan', { rename, dry_run: dryRun });
  }

  /** Change the tags of done downloads (keyed by their URL id). */
  setTags(ids: string[], tags: string[], mode: 'set' | 'add' | 'remove' = 'set') {
    return this.http.post<{ status: string; msg?: string; results?: { id?: string; status: string; msg?: string; tags?: string[] }[] }>(
      'tags', { ids, tags, mode }
    ).pipe(catchError(this.handleHTTPError));
  }

  deleteCookies() {
    return this.http.post<{ status: string; msg?: string }>('delete-cookies', {}).pipe(
      catchError(this.handleHTTPError)
    );
  }

  getCookieStatus() {
    return this.http.get<{ status: string; has_cookies: boolean }>('cookie-status').pipe(
      catchError(this.handleHTTPError)
    );
  }
}
