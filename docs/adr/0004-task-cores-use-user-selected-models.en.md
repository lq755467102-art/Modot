---
status: accepted
---

# Task cores use specialist models selected by the user

[简体中文](0004-task-cores-use-user-selected-models.md)

A child agent uses the parent core's main model configuration to handle work the parent could do itself. A task core extends the parent's capabilities with a different model that the user selects for specialist work. Both use [the native L0 delegation and result contract](0003-native-l0-workers-and-public-plugin-contract.en.md). The parent core reviews the result and owns the delivery.

A task core contribution declares its required model role. The host binds that role to an endpoint and model at dispatch and runs the contribution only while the binding remains valid. Existing contributions without a declared model role continue to run as child agents using the parent's main model. Vision Core is the first built-in task core preset. It uses the existing connection settings for precise image reading and lets the user switch among connected providers and models. The public protocol identifier and historical receipts remain compatible.
