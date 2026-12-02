import { useMemo, useState } from 'react';
import { Check, Copy, Dices, Eye, EyeOff, KeyRound } from 'lucide-react';
import { parse as yamlParse } from 'yaml';
import { PASSWORD_LENGTH_MAX, PASSWORD_LENGTH_MIN, PASSWORD_SET_LIST, passwordEntropyBits, passwordGenerate, passwordOptionRead } from './password-gen.js';
import './Password.css';

// what the block says: its yaml (length, setList, isClear, count), or the props of its marker
function optionOfDataRead(data) {
	let fromYaml = {};
	try {
		const parsed = data?.raw ? yamlParse(String(data.raw)) : null;
		if (parsed && typeof parsed === 'object') fromYaml = parsed;
	} catch {
		// a yaml that does not read gives the defaults; the block still makes passwords
	}
	const fromProp = {};
	if (data?.length !== undefined) fromProp.length = data.length;
	if (data?.count !== undefined) fromProp.count = data.count;
	if (data?.isClear !== undefined) fromProp.isClear = data.isClear === true || data.isClear === 'true';
	return passwordOptionRead({ ...fromYaml, ...fromProp });
}

const strengthTextOf = (bits) => (bits >= 128 ? 'very strong' : bits >= 96 ? 'strong' : bits >= 64 ? 'fair' : 'weak');

// The password generator (doc/README.md#the-password-generator): a block of any document. The
// passwords are drawn in the page by Web Crypto, shown here, and gone when the page is left:
// nothing is written into the document or sent anywhere. What the block says is where it starts;
// the controls change the passwords shown, not the block.
//
//   length: 24              8 to 128
//   setList: [lower, upper, digit, symbol]
//   isClear: false          true: the characters easily mistaken (l 1 I O 0) left out
//   count: 3                how many are shown, 1 to 10
export function PasswordGenerate({ data = {} }) {
	const optionStart = useMemo(() => optionOfDataRead(data), [data?.raw, data?.length, data?.count, data?.isClear]);
	const [option, setOption] = useState(optionStart);
	const [round, setRound] = useState(0);
	const [isShown, setIsShown] = useState(true);
	const [copied, setCopied] = useState(-1);
	const passwordList = useMemo(() => {
		try {
			return Array.from({ length: option.count }, () => passwordGenerate(option));
		} catch {
			return [];
		}
	// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [option, round]);
	const bits = passwordEntropyBits(option);
	const setToggle = (id) => {
		const setIdList = option.setIdList.includes(id) ? option.setIdList.filter((one) => one !== id) : [...option.setIdList, id];
		if (setIdList.length) setOption({ ...option, setIdList });
	};
	const copy = async (index) => {
		try {
			await navigator.clipboard.writeText(passwordList[index]);
			setCopied(index);
			setTimeout(() => setCopied(-1), 1400);
		} catch {
			setCopied(-1);
		}
	};
	return (
		<div className="password-gen not-prose">
			<div className="password-gen-head">
				<span className="password-gen-title"><KeyRound size={14} aria-hidden="true" />Random passwords</span>
				<span className="password-gen-strength" data-strength={strengthTextOf(bits).replace(' ', '-')}>{bits} bits, {strengthTextOf(bits)}</span>
			</div>
			<div className="password-gen-control">
				<label className="password-gen-length">
					<span>Length</span>
					<input type="range" min={PASSWORD_LENGTH_MIN} max={64} value={Math.min(64, option.length)} onChange={(event) => setOption({ ...option, length: Number(event.target.value) })} />
					<input className="password-gen-number" type="number" min={PASSWORD_LENGTH_MIN} max={PASSWORD_LENGTH_MAX} value={option.length} onChange={(event) => setOption(passwordOptionRead({ ...option, setList: option.setIdList, length: event.target.value }))} />
				</label>
				<span className="doc-button-group" role="group" aria-label="Characters">
					{PASSWORD_SET_LIST.map((set) => (
						<button key={set.id} type="button" aria-pressed={option.setIdList.includes(set.id)} onClick={() => setToggle(set.id)}>{set.label}</button>
					))}
				</span>
				<label className="password-gen-check">
					<input type="checkbox" checked={option.isClear} onChange={(event) => setOption({ ...option, isClear: event.target.checked })} />
					<span>No look-alikes</span>
				</label>
				<button type="button" className="doc-button" data-primary onClick={() => setRound(round + 1)}><Dices size={12} aria-hidden="true" />Generate</button>
				<button type="button" className="doc-button-icon" aria-label={isShown ? 'Hide the passwords' : 'Show the passwords'} onClick={() => setIsShown(!isShown)}>{isShown ? <EyeOff size={14} aria-hidden="true" /> : <Eye size={14} aria-hidden="true" />}</button>
			</div>
			<ul className="password-gen-list">
				{passwordList.map((password, index) => (
					<li key={`${round}-${index}`} className="password-gen-row">
						<code className="password-gen-value">{isShown ? password : '•'.repeat(Math.min(password.length, 32))}</code>
						<button type="button" className="doc-button-icon" aria-label="Copy the password" onClick={() => void copy(index)}>{copied === index ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}</button>
					</li>
				))}
			</ul>
			<div className="password-gen-note">Made in this page by Web Crypto: nothing is kept, written or sent.</div>
		</div>
	);
}
