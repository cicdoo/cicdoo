import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { SearchBar } from "@web/search/search_bar/search_bar";
import { MIN_TERM_LENGTH } from "./command_palette_data_search";

const DEBOUNCE_DELAY = 400;

patch(SearchBar.prototype, {
    setup() {
        super.setup(...arguments);
        this.command = useService("command");
        this._paletteTimeout = null;
    },

    _paletteTerm(value) {
        if (!value.startsWith("#")) {
            return null;
        }
        const term = value.slice(1).trim();
        return term.length >= MIN_TERM_LENGTH ? term : null;
    },

    _openDataPalette(input, term) {
        clearTimeout(this._paletteTimeout);
        input.value = "";
        if (this.state.query) {
            this.resetState();
        }
        this.command.openMainPalette({ searchValue: "#" + term });
    },

    onSearchInput(ev) {
        clearTimeout(this._paletteTimeout);
        const value = ev.target.value;
        if (ev.isComposing || !value.startsWith("#")) {
            return super.onSearchInput(...arguments);
        }
        // '#' text is not a view filter: do not trigger field autocompletion.
        if (this.items.length) {
            this.resetState();
        }
        const term = this._paletteTerm(value);
        if (term) {
            const input = ev.target;
            this._paletteTimeout = setTimeout(() => this._openDataPalette(input, term), DEBOUNCE_DELAY);
        }
    },

    onCompositionEnd(ev) {
        const value = ev.target.value;
        if (!value.startsWith("#")) {
            return super.onCompositionEnd(...arguments);
        }
        // '#' text is not a view filter: do not open the field autocompletion.
        clearTimeout(this._paletteTimeout);
        if (this.items.length) {
            this.resetState();
        }
        const term = this._paletteTerm(value);
        if (term) {
            const input = ev.target;
            this._paletteTimeout = setTimeout(() => this._openDataPalette(input, term), DEBOUNCE_DELAY);
        }
    },
});
