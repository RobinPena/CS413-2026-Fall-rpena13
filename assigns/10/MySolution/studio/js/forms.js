// Behavior shared by the sign-in, registration, and password forms, on the
// studio page, on the sign-in portal and on the /register page.
//
// Nothing here talks to the server: the authentication adapter (auth.js) does
// that. These functions only turn its errors into words and wire up the small
// conveniences of a password field. No password field blocks pasting, and
// each carries the autocomplete hint a password manager looks for.

export const MIN_PASSWORD_CHARACTERS = 15;

/** What to tell the user about a failed sign-in, registration, or password change. */
export function describeAuthError(error) {
  switch (error.kind) {
    case "credentials":
    case "validation":
    case "throttled":
    case "capacity":
    case "network":
      return error.message;     // each of these is already written for the user
    case "session":
      return "Your session has ended. Sign in again.";
    case "forbidden":
      return "The server could not confirm that this request came from this page, so it refused it. "
        + "Reload the page and try again.";
    default:
      return "The server could not complete this request. Try again in a moment.";
  }
}

/** How many characters the server will count: Unicode code points, after NFC normalization. */
export function passwordLength(text) {
  return [...text.normalize("NFC")].length;
}

/** A checkbox that shows or hides what is typed in the given password fields. */
export function wireShowPassword(checkbox, ...inputs) {
  const apply = () => {
    for (const input of inputs) input.type = checkbox.checked ? "text" : "password";
  };
  checkbox.addEventListener("change", apply);
  apply();
}

/** Keep `output` saying how long the new password in `input` is. */
export function wireLengthCounter(input, output) {
  const update = () => {
    const length = passwordLength(input.value);
    if (length === 0) output.textContent = "";
    else if (length < MIN_PASSWORD_CHARACTERS) output.textContent = `${length} of ${MIN_PASSWORD_CHARACTERS} so far.`;
    else output.textContent = `${length} characters: long enough.`;
  };
  input.addEventListener("input", update);
  update();
  return update;
}

export function showFormError(element, text) {
  element.textContent = text;
  element.hidden = false;
}

export function clearFormError(element) {
  element.textContent = "";
  element.hidden = true;
}

/** Run `work` with the form's buttons disabled, so one click sends one request. */
export async function whileBusy(form, work) {
  const buttons = [...form.querySelectorAll("button")];
  const wasDisabled = buttons.map((button) => button.disabled);
  for (const button of buttons) button.disabled = true;
  try {
    return await work();
  } finally {
    buttons.forEach((button, index) => { button.disabled = wasDisabled[index]; });
  }
}
