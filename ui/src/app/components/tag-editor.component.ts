import { ChangeDetectionStrategy, ChangeDetectorRef, Component, inject } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { FontAwesomeModule } from '@fortawesome/angular-fontawesome';
import { faTimes } from '@fortawesome/free-solid-svg-icons';
import { NgbActiveModal } from '@ng-bootstrap/ng-bootstrap';

export type TagMode = 'set' | 'add' | 'remove';

export interface TagEditorResult {
  tags: string[];
  mode: TagMode;
}

/**
 * Pop-up that edits tags. The opener sets the inputs on componentInstance:
 * one download (`bulk = false`, the current `tags`) or several (`bulk = true`,
 * where the tags are added to, removed from or replace each one's own).
 * It closes with a TagEditorResult; dismissing it changes nothing.
 */
@Component({
  selector: 'app-tag-editor',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FormsModule, FontAwesomeModule],
  template: `
    <div class="modal-header">
      <h5 class="modal-title text-truncate">
        @if (bulk) { Edit tags of {{ count }} {{ count === 1 ? 'item' : 'items' }} } @else { Edit tags }
      </h5>
      <button type="button" class="btn-close" aria-label="Close" (click)="activeModal.dismiss()"></button>
    </div>
    <div class="modal-body">
      @if (!bulk && title) {
        <p class="small text-body-secondary mb-2 text-break">{{ title }}</p>
      }
      @if (bulk) {
        <div class="btn-group w-100 mb-3" role="group" aria-label="What to do with the tags">
          <input type="radio" class="btn-check" name="tagMode" id="tag-mode-add" value="add" [(ngModel)]="mode">
          <label class="btn btn-outline-primary" for="tag-mode-add">Add</label>
          <input type="radio" class="btn-check" name="tagMode" id="tag-mode-remove" value="remove" [(ngModel)]="mode">
          <label class="btn btn-outline-primary" for="tag-mode-remove">Remove</label>
          <input type="radio" class="btn-check" name="tagMode" id="tag-mode-set" value="set" [(ngModel)]="mode">
          <label class="btn btn-outline-primary" for="tag-mode-set">Replace all</label>
        </div>
      }
      <div class="tag-box form-control d-flex flex-wrap gap-1 align-items-center" (click)="focusInput(input)">
        @for (tag of tags; track tag) {
          <span class="badge rounded-pill text-bg-primary d-inline-flex align-items-center">
            {{ tag }}
            <button type="button" class="btn btn-link p-0 ms-1 text-white lh-1" [attr.aria-label]="'Remove tag ' + tag"
              (click)="removeTag(tag); $event.stopPropagation()"><fa-icon [icon]="faTimes" size="xs" /></button>
          </span>
        }
        <input #input type="text" class="tag-input flex-grow-1" list="tag-suggestions"
          [placeholder]="tags.length ? '' : 'Type a tag and press Enter'"
          [(ngModel)]="draft" (keydown)="onKey($event, input)" ngbAutofocus>
      </div>
      <datalist id="tag-suggestions">
        @for (s of suggestionsFor(); track s) { <option [value]="s"></option> }
      </datalist>
      @if (suggestionsFor().length) {
        <div class="mt-2 d-flex flex-wrap gap-1">
          @for (s of suggestionsFor().slice(0, 15); track s) {
            <button type="button" class="btn btn-sm btn-outline-secondary py-0" (click)="addTag(s); input.value = ''; draft = ''; input.focus()">+ {{ s }}</button>
          }
        </div>
      }
      <small class="d-block mt-2 text-body-secondary">
        Saved next to each video as <code>&lt;ID&gt;.tags.json</code>.
        @if (bulk && mode === 'set') { Replaces every selected item's tags. }
        @if (!bulk && sourceUrl) { <br>Source: <a [href]="sourceUrl" target="_blank" rel="noopener" class="text-break">{{ sourceUrl }}</a> }
      </small>
    </div>
    <div class="modal-footer">
      <button type="button" class="btn btn-secondary" (click)="activeModal.dismiss()">Cancel</button>
      <button type="button" class="btn btn-primary" [disabled]="bulk && mode !== 'set' && !tags.length && !draft.trim()" (click)="save()">Save</button>
    </div>
  `,
  styles: [`
    .tag-box { min-height: 2.6rem; cursor: text; }
    .tag-input { border: 0; outline: 0; background: transparent; color: inherit; min-width: 8rem; }
  `],
})
export class TagEditorComponent {
  readonly activeModal = inject(NgbActiveModal);
  private cdr = inject(ChangeDetectorRef);
  readonly faTimes = faTimes;

  // Inputs, set by the opener.
  bulk = false;
  count = 1;
  title = '';
  sourceUrl = '';
  tags: string[] = [];
  knownTags: string[] = [];

  mode: TagMode = 'add';
  draft = '';

  suggestionsFor(): string[] {
    const have = new Set(this.tags.map(t => t.toLocaleLowerCase()));
    const q = this.draft.trim().toLocaleLowerCase();
    return this.knownTags.filter(t => !have.has(t.toLocaleLowerCase()) && (!q || t.toLocaleLowerCase().includes(q)));
  }

  focusInput(input: HTMLInputElement) {
    input.focus();
  }

  addTag(raw: string) {
    for (const part of raw.split(',')) {
      const tag = part.replace(/\s+/g, ' ').trim();
      if (tag && !this.tags.some(t => t.toLocaleLowerCase() === tag.toLocaleLowerCase())) {
        this.tags = [...this.tags, tag];
      }
    }
    this.cdr.markForCheck();
  }

  removeTag(tag: string) {
    this.tags = this.tags.filter(t => t !== tag);
    this.cdr.markForCheck();
  }

  commitDraft(input?: HTMLInputElement) {
    const text = input ? input.value : this.draft;
    // The element is cleared directly: ngModel skips writing '' back when
    // its last checked value was already '', leaving the old text in place.
    this.draft = '';
    if (input) input.value = '';
    if (text.trim()) {
      this.addTag(text);
    }
  }

  onKey(event: KeyboardEvent, input: HTMLInputElement) {
    if (event.key === 'Enter' || event.key === ',') {
      event.preventDefault();
      if (!input.value.trim() && event.key === 'Enter') {
        this.save();
        return;
      }
      this.commitDraft(input);
    } else if (event.key === 'Backspace' && !input.value && this.tags.length) {
      this.tags = this.tags.slice(0, -1);
    }
  }

  save() {
    this.commitDraft();
    const result: TagEditorResult = { tags: this.tags, mode: this.bulk ? this.mode : 'set' };
    this.activeModal.close(result);
  }
}
