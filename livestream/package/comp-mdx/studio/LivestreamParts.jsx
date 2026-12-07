import { useState } from 'react';
import { Check, Copy } from 'lucide-react';

// The small pieces the places and the dialogs of the console share, beside what every console has
// (remote-console: RemoteTable.jsx, RemotePlace.jsx, RemoteDialog.jsx).

// a label with its value at the right of the row, and what acts on the value after it
export function FactAct({ label, value, title, children }) {
	return (
		<div className="doc-fact livestream-fact" title={title}>
			<span className="doc-fact-label">{label}</span>
			<span className="livestream-fact-act">
				{value !== undefined ? <span className="doc-fact-value">{value}</span> : null}
				{children}
			</span>
		</div>
	);
}

// the button copying a value that is asked for when it is copied (an address holding the stream
// key, which nothing of the page keeps): a check for a moment once copied
export function CopyAskButton({ textGet, title, isDisabled = false }) {
	const [isCopied, isCopiedSet] = useState(false);
	const copy = async () => {
		const text = await textGet();
		if (!text) return;
		try {
			await navigator.clipboard.writeText(text);
			isCopiedSet(true);
			setTimeout(() => isCopiedSet(false), 1400);
		} catch {
			// a page without the clipboard: the value is shown to select (Show)
		}
	};
	return (
		<button type="button" className="doc-button" title={title} disabled={isDisabled} onClick={() => void copy()}>
			{isCopied ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}<span>{isCopied ? 'Copied' : 'Copy'}</span>
		</button>
	);
}
