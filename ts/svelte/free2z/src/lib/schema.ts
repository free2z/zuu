import { z } from "zod";

// Select the interpreter before constructing any schemas. Zod's generated
// validator otherwise tests dynamic JavaScript compilation in each document.
z.config({ jitless: true });

export { z };
