package com.domovoi.app.ui.screens.recipes

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.domovoi.app.LocalApp
import com.domovoi.app.LocalToast
import com.domovoi.app.ui.components.DomovoiCard
import com.domovoi.app.ui.components.PageHeader
import com.domovoi.app.ui.components.openWebLink
import com.domovoi.app.ui.screens.home.dashboardUrl
import com.domovoi.app.ui.theme.Domovoi

/*
 * Recipes (1.6.0, the web's #recipes, Tools → Recipes): the household's
 * recipe library, the same recipes a room cooks ("let's cook banana
 * bread"). For now the app opens the dashboard's page; a room in room mode
 * shows the step it is cooking (roommode/RoomDisplay.kt).
 */

/** The dashboard's recipes page. */
internal const val RECIPES_DASHBOARD_HASH = "#recipes"

internal const val RECIPES_SUB = "your household's recipes, read aloud step by step"
internal const val RECIPES_ON_DASHBOARD =
    "Recipes are added, searched and changed on the dashboard. Say “let's cook …” in a room to cook one step by step."

@Composable
fun RecipesScreen() {
    val app = LocalApp.current
    val toast = LocalToast.current
    val context = LocalContext.current
    val serverUrl by app.prefs.serverUrl.collectAsState()
    val url = dashboardUrl(serverUrl, RECIPES_DASHBOARD_HASH)
    Column(Modifier.fillMaxSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        PageHeader("Recipes", RECIPES_SUB)
        DomovoiCard(Modifier.fillMaxWidth()) {
            Text(RECIPES_ON_DASHBOARD, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fgMuted)
            Spacer(Modifier.size(10.dp))
            if (url != null) {
                Button(onClick = { if (!openWebLink(context, url)) toast("no browser found to open the dashboard") }) {
                    Icon(Icons.AutoMirrored.Filled.OpenInNew, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.size(6.dp))
                    Text("Open on the dashboard")
                }
            } else {
                Text("No server connected — add one under Phones & browsers first.",
                    style = MaterialTheme.typography.bodySmall, color = Domovoi.colors.fgMuted)
            }
        }
    }
}
