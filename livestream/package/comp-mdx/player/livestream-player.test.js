import assert from 'node:assert/strict';
import test from 'node:test';
import { livestreamWhipResourceUrlGet } from './livestream-player.js';

test('the session of a sender keeps the path the engine is served below', () => {
	assert.equal(
		livestreamWhipResourceUrlGet('https://edge.example/e/abc123/app/stream?direction=whip&key=k', '/app/stream/Xy12?direction=whip'),
		'https://edge.example/e/abc123/app/stream/Xy12?direction=whip',
	);
	// an engine reached at its own root names the session as it is
	assert.equal(
		livestreamWhipResourceUrlGet('http://127.0.0.1:3333/app/stream?direction=whip&key=k', '/app/stream/Xy12?direction=whip'),
		'http://127.0.0.1:3333/app/stream/Xy12?direction=whip',
	);
	// a session named at another place is left as named
	assert.equal(
		livestreamWhipResourceUrlGet('https://edge.example/e/abc123/app/stream?direction=whip', 'https://other.example/app/stream/Xy12'),
		'https://other.example/app/stream/Xy12',
	);
	assert.equal(livestreamWhipResourceUrlGet('https://edge.example/e/abc123/app/stream?direction=whip', '/elsewhere/Xy12'), 'https://edge.example/elsewhere/Xy12');
});
