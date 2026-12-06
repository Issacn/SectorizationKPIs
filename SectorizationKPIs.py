
import os
import time
import math

from qgis.core import (
    QgsProject,
    QgsFeatureRequest,
    QgsVectorDataProvider,
    QgsMessageLog,
    Qgis
)

from qgis.PyQt.QtWidgets import (
    QAction,
    QMessageBox,
    QProgressDialog,
    QApplication
)

from qgis.PyQt.QtGui import QIcon


# ============================================================
# CONFIGURATION
# ============================================================

CSV_LAYER_NAME = 'InputFile'

SHP_LAYER_NAMES = [
    'NRCell_KPI1',
    'NRCell_KPI2',
    'NRCell_KPI3'
]

ID_FIELD = 'Cellname'

BATCH_SIZE = 5000

# True  = Empty CSV values overwrite existing values
# False = Empty CSV values are skipped
UPDATE_EMPTY_VALUES = True


# ============================================================
# VALUE COMPARISON
# ============================================================

def values_equal(old_value, new_value):

    # None and empty string are treated as equivalent
    if old_value is None or old_value == '':
        return new_value is None or new_value == ''

    if new_value is None or new_value == '':
        return False

    # Handle NaN
    try:
        if (
            math.isnan(float(old_value))
            and math.isnan(float(new_value))
        ):
            return True

    except (TypeError, ValueError, OverflowError):
        pass

    # Numeric comparison
    if isinstance(old_value, (int, float)) and isinstance(
        new_value, (int, float)
    ):
        return old_value == new_value

    return old_value == new_value


# ============================================================
# MAIN QGIS PLUGIN CLASS
# ============================================================

class SectorizationKPIsPlugin:

    def __init__(self, iface):

        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)

        self.action = None
        self.toolbar = None


    # ========================================================
    # INITIALIZE PLUGIN
    # ========================================================

    def initGui(self):

        icon_path = os.path.join(
            self.plugin_dir,
            'logo.png'
        )

        self.action = QAction(
            QIcon(icon_path),
            'Sectorization KPIs',
            self.iface.mainWindow()
        )

        self.action.setToolTip(
            'Bulk update NRCell KPI'
        )

        self.action.triggered.connect(self.run)

        # Add QGIS menu
        self.iface.addPluginToMenu(
            '&Sectorization KPIs',
            self.action
        )

        # Add toolbar icon
        self.iface.addToolBarIcon(self.action)


    # ========================================================
    # UNLOAD PLUGIN
    # ========================================================

    def unload(self):

        if self.action:

            self.iface.removePluginMenu(
                '&Sectorization KPIs',
                self.action
            )

            self.iface.removeToolBarIcon(self.action)

            self.action = None


    # ========================================================
    # BUTTON ACTION
    # ========================================================

    def run(self):

        answer = QMessageBox.question(
            self.iface.mainWindow(),
            'Sectorization KPIs',
            'Start update for all configured shapefiles?',
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )

        if answer != QMessageBox.Yes:
            return

        try:

            results = self.update_shapefiles()

            if results is None:
                return

            self.show_summary(results)

        except Exception as e:

            QMessageBox.critical(
                self.iface.mainWindow(),
                'Sectorization KPIs - Error',
                str(e)
            )

            QgsMessageLog.logMessage(
                str(e),
                'Sectorization KPIs',
                Qgis.Critical
            )


    # ========================================================
    # MAIN UPDATE ENGINE
    # ========================================================

    def update_shapefiles(self):

        start_time = time.perf_counter()

        project = QgsProject.instance()

        # ----------------------------------------------------
        # 1. GET CSV LAYER
        # ----------------------------------------------------

        csv_layers = project.mapLayersByName(
            CSV_LAYER_NAME
        )

        if not csv_layers:

            raise Exception(
                f'CSV layer not found: {CSV_LAYER_NAME}'
            )

        csv_layer = csv_layers[0]

        if not csv_layer.isValid():

            raise Exception('Invalid CSV layer.')

        # ----------------------------------------------------
        # 2. GET TARGET SHAPEFILES
        # ----------------------------------------------------

        target_layers = []

        for layer_name in SHP_LAYER_NAMES:

            layers = project.mapLayersByName(
                layer_name
            )

            if not layers:

                print(f'Layer not found: {layer_name}')
                continue

            layer = layers[0]

            if not layer.isValid():
                continue

            if layer.isEditable():

                print(
                    f'Layer already editing: {layer_name}'
                )
                continue

            provider = layer.dataProvider()

            if not (
                provider.capabilities()
                & QgsVectorDataProvider.ChangeAttributeValues
            ):

                print(
                    f'Update not supported: {layer_name}'
                )
                continue

            target_layers.append(layer)

        if not target_layers:

            raise Exception(
                'No valid target shapefiles found.'
            )

        # ----------------------------------------------------
        # 3. IDENTIFY COMMON FIELDS
        # ----------------------------------------------------

        target_configs = []

        all_required_fields = set()

        csv_field_names = [
            csv_layer.fields().at(i).name()
            for i in range(len(csv_layer.fields()))
        ]

        for layer in target_layers:

            shp_fields = {
                layer.fields().at(i).name(): i
                for i in range(len(layer.fields()))
            }

            csv_fields = {
                csv_layer.fields().at(i).name(): i
                for i in range(len(csv_layer.fields()))
            }

            if (
                ID_FIELD not in shp_fields
                or ID_FIELD not in csv_fields
            ):

                print(
                    f'ID field missing: {layer.name()}'
                )
                continue

            common_fields = [
                name for name in csv_field_names
                if name != ID_FIELD and name in shp_fields
            ]

            if not common_fields:
                continue

            target_configs.append({

                'name': layer.name(),

                'layer': layer,

                'provider': layer.dataProvider(),

                'common_fields': common_fields,

                'shp_indexes': [
                    shp_fields[name]
                    for name in common_fields
                ]

            })

            all_required_fields.update(common_fields)

        if not target_configs:

            raise Exception(
                'No matching fields found in target layers.'
            )

        # ----------------------------------------------------
        # 4. LOAD CSV INTO MEMORY ONCE
        # ----------------------------------------------------

        csv_fields_to_load = sorted(
            all_required_fields
        )

        csv_request = QgsFeatureRequest()

        csv_request.setSubsetOfAttributes(
            [ID_FIELD] + csv_fields_to_load,
            csv_layer.fields()
        )

        csv_data = {}

        csv_count = 0
        duplicate_count = 0

        for feat in csv_layer.getFeatures(csv_request):

            row_id = feat[ID_FIELD]

            if row_id is None:
                continue

            row_id = str(row_id).strip()

            if not row_id:
                continue

            values = {
                name: feat[name]
                for name in csv_fields_to_load
            }

            if row_id in csv_data:
                duplicate_count += 1

            # Last occurrence wins
            csv_data[row_id] = values

            csv_count += 1

        # ----------------------------------------------------
        # 5. PROCESS EACH SHAPEFILE
        # ----------------------------------------------------

        results = []

        for config in target_configs:

            layer = config['layer']

            provider = config['provider']

            layer_name = config['name']

            common_fields = config['common_fields']

            shp_indexes = config['shp_indexes']

            layer_start = time.perf_counter()

            print(
                f'Starting update: {layer_name}'
            )

            # -----------------------------------------------
            # Feature request
            # -----------------------------------------------

            shp_request = QgsFeatureRequest()

            shp_request.setSubsetOfAttributes(
                [ID_FIELD] + common_fields,
                layer.fields()
            )

            changes = {}

            matched = 0
            unchanged = 0
            changed_features = 0
            changed_attributes = 0
            updated = 0
            batches = 0
            failed = 0
            skipped_empty = 0

            layer_error = None

            # -----------------------------------------------
            # Progress dialog
            # -----------------------------------------------

            progress = QProgressDialog(
                f'Updating {layer_name}...',
                None,
                0,
                layer.featureCount(),
                self.iface.mainWindow()
            )

            progress.setWindowTitle(
                'Sectorization KPIs'
            )

            progress.setMinimumDuration(0)
            progress.setValue(0)

            processed = 0

            # -----------------------------------------------
            # Compare and update
            # -----------------------------------------------

            try:

                for feat in layer.getFeatures(shp_request):

                    processed += 1

                    if processed % 500 == 0:

                        progress.setValue(processed)

                        QApplication.processEvents()

                    row_id = feat[ID_FIELD]

                    if row_id is None:
                        continue

                    row_id = str(row_id).strip()

                    new_values = csv_data.get(row_id)

                    if new_values is None:
                        continue

                    matched += 1

                    attr_changes = {}

                    for field_name, shp_idx in zip(
                        common_fields,
                        shp_indexes
                    ):

                        new_value = new_values[field_name]

                        # Skip empty CSV values
                        if not UPDATE_EMPTY_VALUES:

                            if (
                                new_value is None
                                or str(new_value).strip() == ''
                            ):

                                skipped_empty += 1
                                continue

                        old_value = feat[shp_idx]

                        # Change detection
                        if not values_equal(
                            old_value,
                            new_value
                        ):

                            attr_changes[shp_idx] = new_value

                    if not attr_changes:

                        unchanged += 1
                        continue

                    changed_features += 1

                    changed_attributes += len(
                        attr_changes
                    )

                    changes[feat.id()] = attr_changes

                    # ---------------------------------------
                    # Bulk write
                    # ---------------------------------------

                    if len(changes) >= BATCH_SIZE:

                        success = provider.changeAttributeValues(
                            changes
                        )

                        if not success:

                            failed += 1

                            raise Exception(
                                f'Batch {batches + 1} failed'
                            )

                        updated += len(changes)

                        batches += 1

                        changes.clear()

                # -------------------------------------------
                # Final batch
                # -------------------------------------------

                if changes:

                    success = provider.changeAttributeValues(
                        changes
                    )

                    if not success:

                        failed += 1

                        raise Exception(
                            'Final batch update failed'
                        )

                    updated += len(changes)

                    batches += 1

                    changes.clear()

            except Exception as e:

                layer_error = str(e)

            finally:

                progress.setValue(
                    layer.featureCount()
                )

                progress.close()

            # -----------------------------------------------
            # Refresh layer
            # -----------------------------------------------

            layer.triggerRepaint()

            layer_elapsed = (
                time.perf_counter() - layer_start
            )

            results.append({

                'name': layer_name,

                'matched': matched,

                'unchanged': unchanged,

                'changed_features': changed_features,

                'changed_attributes': changed_attributes,

                'updated': updated,

                'batches': batches,

                'failed': failed,

                'skipped_empty': skipped_empty,

                'time': layer_elapsed,

                'error': layer_error

            })

        # ----------------------------------------------------
        # 6. FINAL TOTALS
        # ----------------------------------------------------

        total_elapsed = (
            time.perf_counter() - start_time
        )

        return {

            'csv_count': csv_count,

            'unique_ids': len(csv_data),

            'duplicates': duplicate_count,

            'results': results,

            'total_time': total_elapsed

        }


    # ========================================================
    # 7. DISPLAY FINAL SUMMARY
    # ========================================================

    def show_summary(self, data):

        results = data['results']

        total_matched = sum(
            r['matched'] for r in results
        )

        total_unchanged = sum(
            r['unchanged'] for r in results
        )

        total_changed = sum(
            r['changed_features'] for r in results
        )

        total_attributes = sum(
            r['changed_attributes'] for r in results
        )

        total_updated = sum(
            r['updated'] for r in results
        )

        total_failed = sum(
            r['failed'] for r in results
        )

        message = []

        message.append(
            'SMART CSV UPDATE COMPLETED\n'
        )

        message.append(
            f"CSV records loaded : {data['csv_count']:,}"
        )

        message.append(
            f"Unique CSV IDs     : {data['unique_ids']:,}"
        )

        message.append(
            f"Duplicate CSV IDs  : {data['duplicates']:,}"
        )

        message.append('\n' + '-' * 35 + '\n')

        for r in results:

            message.append(
                f"\n{r['name']}"
            )

            message.append(
                f"Matched       : {r['matched']:,}"
            )

            message.append(
                f"Unchanged     : {r['unchanged']:,}"
            )

            message.append(
                f"Changed       : {r['changed_features']:,}"
            )

            message.append(
                f"Changed fields: {r['changed_attributes']:,}"
            )

            message.append(
                f"Updated       : {r['updated']:,}"
            )

            message.append(
                f"Time          : {r['time']:.2f} sec"
            )

            if r['error']:

                message.append(
                    f"ERROR         : {r['error']}"
                )

        message.append('\n' + '-' * 35 + '\n')

        message.append(
            f"TOTAL MATCHED     : {total_matched:,}"
        )

        message.append(
            f"TOTAL UNCHANGED   : {total_unchanged:,}"
        )

        message.append(
            f"TOTAL CHANGED     : {total_changed:,}"
        )

        message.append(
            f"TOTAL ATTRIBUTES  : {total_attributes:,}"
        )

        message.append(
            f"TOTAL UPDATED     : {total_updated:,}"
        )

        message.append(
            f"TOTAL FAILURES    : {total_failed:,}"
        )

        message.append(
            f"TOTAL TIME        : {data['total_time']:.2f} sec"
        )

        final_message = '\n'.join(message)

        if total_failed > 0 or any(
            r['error'] for r in results
        ):

            QMessageBox.warning(
                self.iface.mainWindow(),
                'Sectorization KPIs - Completed with Errors',
                final_message
            )

        else:

            QMessageBox.information(
                self.iface.mainWindow(),
                'Sectorization KPIs - Success',
                final_message
            )

        QgsMessageLog.logMessage(
            final_message,
            'Sectorization KPIs',
            Qgis.Info
        )
