/**
 * Time and Sales page functionality
 * Loads and displays time and sales reports dynamically
 */

// Load Time and Sales reports dynamically from the manifest file
async function loadReports(yearFilter = null, monthFilter = null) {
    try {
        // Clear previous results
        const tableBody = document.getElementById('reportsTableBody');
        tableBody.innerHTML = '';
        document.getElementById('loading').style.display = 'block';
        document.getElementById('reportsContainer').style.display = 'none';
        document.getElementById('error').style.display = 'none';

        const manifestUrl = '/files/time-and-sales/manifest.json';
        console.log('Fetching manifest from:', manifestUrl);
        const response = await fetch(manifestUrl);

        if (!response.ok) {
            throw new Error(`HTTP ${response.status}: ${response.statusText}`);
        }

        const contentType = response.headers.get('content-type');
        if (!contentType || !contentType.includes('application/json')) {
            throw new Error(`Expected JSON response, got ${contentType}`);
        }

        const data = await response.json();

        if (data.files && data.files.length > 0) {
            // Apply client-side filtering if year/month specified
            let filteredFiles = data.files;
            if (yearFilter || monthFilter) {
                filteredFiles = data.files.filter(file => {
                    const dateMatch = file.filename.match(/^(\d{4})(\d{2})(\d{2})-/);
                    if (!dateMatch) return false;

                    const fileYear = dateMatch[1];
                    const fileMonth = dateMatch[2];

                    if (yearFilter && fileYear !== yearFilter) return false;
                    if (monthFilter && fileMonth !== monthFilter) return false;

                    return true;
                });
            }

            if (filteredFiles.length > 0) {
                displayReports(filteredFiles);
            } else {
                showNoReports();
            }
        } else {
            showNoReports();
        }
    } catch (error) {
        console.error('Error loading reports:', error);
        showError();
    }
}

function displayReports(files) {
    const tableBody = document.getElementById('reportsTableBody');
    const container = document.getElementById('reportsContainer');
    const loading = document.getElementById('loading');

    // Sort files by filename (newest first, since filenames start with YYYYMMDD)
    files.sort((a, b) => b.filename.localeCompare(a.filename));

    files.forEach(file => {
        const row = document.createElement('tr');

        // Parse the date from filename (format: YYYYMMDD-time-and-sales.csv)
        // This represents the date the report content is FOR
        const dateMatch = file.filename.match(/^(\d{4})(\d{2})(\d{2})-/);

        // Skip files that don't match the expected pattern
        if (!dateMatch) {
            console.warn('Skipping file with invalid filename format:', file.filename);
            return;
        }

        const year = dateMatch[1];
        const month = dateMatch[2];
        const day = dateMatch[3];

        // Create formatted date for display - this is the report content date
        const date = new Date(year, month - 1, day);
        const reportContentDate = date.toLocaleDateString('en-US', {
            year: 'numeric',
            month: 'short',
            day: 'numeric'
        });

        // Format last modified date and time - this is when the file was last updated
        const lastModifiedDateTime = new Date(file.lastModified).toLocaleString('en-US', {
            year: 'numeric',
            month: 'short',
            day: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
            timeZoneName: 'short'
        });

        // Add modification indicator if the file was modified
        const modificationIndicator = file.wasModified ? ' <span class="modified-indicator" title="This report has been updated">↻</span>' : '';

        // Add ETag as cache-busting query parameter - use actual filename from manifest
        const cacheBustUrl = file.eTag ? `/files/time-and-sales/${file.filename}?v=${file.eTag}` : `/files/time-and-sales/${file.filename}`;

        row.innerHTML = `
            <td class="document-name">
                <a href="${cacheBustUrl}" target="_blank">
                    Time & Sales Report - ${reportContentDate}
                </a>${modificationIndicator}
            </td>
            <td>${lastModifiedDateTime}</td>
        `;

        tableBody.appendChild(row);
    });

    loading.style.display = 'none';
    container.style.display = 'block';
}

function showNoReports() {
    const loading = document.getElementById('loading');
    loading.innerHTML = '<p>No reports are currently available.</p>';
}

function showError() {
    document.getElementById('loading').style.display = 'none';
    const errorElement = document.getElementById('error');
    errorElement.style.display = 'block';
    errorElement.innerHTML = '<p>Unable to load Time and Sales Reports at this time. Please try again later or contact support if the issue persists.</p>';
}

function formatFileSize(bytes) {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
}

function applyFilter() {
    const year = /** @type {HTMLInputElement} */ (document.getElementById('yearFilter')).value;
    const month = /** @type {HTMLInputElement} */ (document.getElementById('monthFilter')).value;

    console.log('Applying filter:', { year, month });
    loadReports(year, month);
}

// Load reports when page loads
document.addEventListener('DOMContentLoaded', function() {
    loadReports();

    // Add event listener for the Apply Filter button
    const applyFilterBtn = document.getElementById('applyFilterBtn');
    if (applyFilterBtn) {
        applyFilterBtn.addEventListener('click', applyFilter);
    }
});