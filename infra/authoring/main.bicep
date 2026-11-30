targetScope = 'resourceGroup'

param location string = resourceGroup().location
param administratorObjectId string
param administratorName string
param allowedDatabaseAddresses array
param databaseName string = 'authoring'

var suffix = uniqueString(resourceGroup().id)
var tags = {
  application: 'fabric-demo-gallery'
  environment: 'authoring-staging'
}

resource serviceIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-fdg-authoring-service'
  location: location
  tags: tags
}

resource database 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: 'fdg-authoring-stg-${suffix}'
  location: location
  tags: tags
  sku: {
    name: 'Standard_B1ms'
    tier: 'Burstable'
  }
  properties: {
    version: '16'
    createMode: 'Default'
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Disabled'
      tenantId: tenant().tenantId
    }
    storage: {
      storageSizeGB: 32
      autoGrow: 'Disabled'
    }
    backup: {
      backupRetentionDays: 7
      geoRedundantBackup: 'Disabled'
    }
    highAvailability: {
      mode: 'Disabled'
    }
    network: {
      publicNetworkAccess: 'Enabled'
    }
  }
}

resource administrator 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = {
  parent: database
  name: administratorObjectId
  properties: {
    principalName: administratorName
    principalType: 'User'
    tenantId: tenant().tenantId
  }
}

resource authoringDatabase 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: database
  name: databaseName
  properties: {
    charset: 'UTF8'
    collation: 'en_US.utf8'
  }
}

@batchSize(1)
resource databaseFirewall 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = [for (address, index) in allowedDatabaseAddresses: {
  parent: database
  name: 'authoring-caller-${index}'
  dependsOn: [
    administrator
    authoringDatabase
  ]
  properties: {
    startIpAddress: address
    endIpAddress: address
  }
}]

resource sessionPool 'Microsoft.App/sessionPools@2025-02-02-preview' = {
  name: 'fdgauthoring${suffix}'
  location: location
  tags: tags
  identity: {
    type: 'None'
  }
  properties: {
    containerType: 'PythonLTS'
    poolManagementType: 'Dynamic'
    scaleConfiguration: {
      maxConcurrentSessions: 5
      readySessionInstances: 0
    }
    dynamicPoolConfiguration: {
      lifecycleConfiguration: {
        lifecycleType: 'Timed'
        cooldownPeriodInSeconds: 300
      }
    }
    sessionNetworkConfiguration: {
      status: 'EgressDisabled'
    }
  }
}

resource sessionExecutor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: sessionPool
  name: guid(sessionPool.id, serviceIdentity.id, 'session-executor')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '0fb8eba5-a2bb-4abe-b1c1-49dfad359bb0')
    principalId: serviceIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource sessionReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: sessionPool
  name: guid(sessionPool.id, serviceIdentity.id, 'session-policy-reader')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'acdd72a7-3385-48ef-bd42-f606fba81ae7')
    principalId: serviceIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

output databaseHost string = database.properties.fullyQualifiedDomainName
output databaseResourceId string = database.id
output database string = authoringDatabase.name
output sessionPoolResourceId string = sessionPool.id
output sessionPoolEndpoint string = sessionPool.properties.poolManagementEndpoint
output serviceIdentityResourceId string = serviceIdentity.id
output serviceIdentityClientId string = serviceIdentity.properties.clientId
output serviceIdentityPrincipalId string = serviceIdentity.properties.principalId
