// Reserved for the feedback agent. The workspace supplies an empty container.
export async function mount() {}

export async function unmount({domElement}) {
  domElement.replaceChildren();
}
