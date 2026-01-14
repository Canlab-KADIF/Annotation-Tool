package ai.basic.x1.adapter.dto;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/**
 * Response DTO for raw data path endpoint
 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class RawDataPathDTO {
    
    /**
     * Full filesystem path to the original zip file
     */
    private String zipPath;
    
    /**
     * Dataset name
     */
    private String datasetName;
}
