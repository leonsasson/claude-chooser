def shared:
  {mcpServers: (.mcpServers // {}), projects: ((.projects // {}) | with_entries(.value |= with_entries(select(.key | IN("mcpServers", "enabledMcpjsonServers", "disabledMcpjsonServers", "enableAllProjectMcpServers", "hasTrustDialogAccepted", "hasClaudeMdExternalIncludesApproved", "allowedTools")))))};
reduce .[] as $d ({}; . * ($d | shared))
